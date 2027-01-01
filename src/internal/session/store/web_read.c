#include "internal/sqliteutil/store.h"

static const char *column_text(sqlite3_stmt *stmt, int col) {
    return (const char *)sqlite3_column_text(stmt, col);
}

/* text_content is an index projection, not the canonical message body. */
static json_t *text_part(sqlite3_stmt *stmt, int col) {
    const char *body = column_text(stmt, col);
    if (!body)
        return NULL;
    json_t *parts = json_loadb(body, (size_t)sqlite3_column_bytes(stmt, col),
                               JSON_REJECT_DUPLICATES | JSON_ALLOW_NUL, NULL);
    json_t *text = NULL;
    if (json_array_size(parts) == 1) {
        json_t *part = json_array_get(parts, 0);
        json_t *type = json_object_get(part, "Type");
        json_t *value = json_object_get(part, "Text");
        if (json_string_length(type) == 4 && !memcmp(json_string_value(type), "text", 4) &&
            json_is_string(value))
            text = json_incref(value);
    }
    json_decref(parts);
    return text;
}

json_t *db_web_read(sqlite3 *db, const char *selector) {
    static const char session_sql[] =
        "SELECT id,number,COALESCE(NULLIF(provider_key,''),provider),model,"
        "COALESCE(NULLIF(name,''),NULLIF(generated_short_title,''),summary,''),"
        "CAST(round(unixepoch(db_timestamp(created_at),'subsec')*1000) AS INTEGER),"
        "CAST(round(unixepoch(db_timestamp(updated_at),'subsec')*1000) AS INTEGER) "
        "FROM main.sessions WHERE origin='web' AND (id=?1 OR CAST(number AS TEXT)=?1) "
        "ORDER BY (id=?1) DESC LIMIT 1";
    static const char message_sql[] =
        "SELECT role='user',role='assistant',parts,client_message_id,response_id,"
        "CAST(round(unixepoch(db_timestamp(created_at),'subsec')*1000) AS INTEGER) "
        "FROM main.messages WHERE session_id=?1 AND NOT (role='system' AND sequence=0) ORDER BY "
        "sequence,id";
    sqlite3_stmt *stmt = NULL;
    json_t *chat = NULL, *user = NULL, *client = NULL;
    json_int_t at = 0;
    if (!db || !selector || !*selector)
        return NULL;
    if (sqlite3_prepare_v2(db, session_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, selector, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_step(stmt) != SQLITE_ROW || sqlite3_column_int64(stmt, 1) < 1 ||
        sqlite3_column_type(stmt, 5) == SQLITE_NULL || sqlite3_column_int64(stmt, 5) < 0 ||
        sqlite3_column_type(stmt, 6) == SQLITE_NULL || sqlite3_column_int64(stmt, 6) < 0)
        goto fail;
    chat = json_pack("{s:s,s:I,s:s,s:s,s:s,s:I,s:I,s:[]}", "id", column_text(stmt, 0), "number",
                     (json_int_t)sqlite3_column_int64(stmt, 1), "provider", column_text(stmt, 2),
                     "model", column_text(stmt, 3), "title", column_text(stmt, 4), "created",
                     (json_int_t)sqlite3_column_int64(stmt, 5), "updated",
                     (json_int_t)sqlite3_column_int64(stmt, 6), "turns");
    sqlite3_finalize(stmt);
    stmt = NULL;
    if (!chat || sqlite3_prepare_v2(db, message_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, js_text(chat, "id"), -1, SQLITE_TRANSIENT) != SQLITE_OK)
        goto fail;
    json_t *turns = json_object_get(chat, "turns");
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (!user) {
            if (!sqlite3_column_int(stmt, 0) || sqlite3_column_type(stmt, 5) == SQLITE_NULL ||
                sqlite3_column_int64(stmt, 5) < 0)
                goto fail;
            user = text_part(stmt, 2);
            const char *value = column_text(stmt, 3);
            client = value ? json_stringn(value, (size_t)sqlite3_column_bytes(stmt, 3)) : NULL;
            if (!user || !client)
                goto fail;
            at = (json_int_t)sqlite3_column_int64(stmt, 5);
        } else {
            if (!sqlite3_column_int(stmt, 1))
                goto fail;
            json_t *answer = text_part(stmt, 2);
            if (!answer)
                goto fail;
            json_t *turn = json_pack("{s:O,s:O,s:O,s:s,s:I}", "user", user, "answer", answer, "client",
                                     client, "response", column_text(stmt, 4), "at", at);
            json_decref(answer);
            if (!turn || json_array_append_new(turns, turn))
                goto fail;
            json_decref(user);
            json_decref(client);
            user = client = NULL;
        }
    }
    if (rc != SQLITE_DONE || user)
        goto fail;
    /* Do not resume an incomplete transcript. */
    sqlite3_finalize(stmt);
    json_decref(user);
    json_decref(client);
    return chat;

fail:
    sqlite3_finalize(stmt);
    json_decref(user);
    json_decref(client);
    json_decref(chat);
    return NULL;
}
