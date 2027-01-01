#define _POSIX_C_SOURCE 200809L
#include "internal/sqliteutil/store.h"

static const char *web_text(json_t *obj, const char *key) {
    json_t *field = json_object_get(obj, key);
    const char *value = json_string_value(field);
    return value && strlen(value) == json_string_length(field) ? value : NULL;
}

static int web_stamp(json_t *field, char out[25]) {
    if (!json_is_integer(field))
        return -1;
    json_int_t ms = json_integer_value(field);
    if (ms < 0 || ms > 253402300799999LL)
        return -1;
    time_t sec = (time_t)(ms / 1000);
    struct tm tm;
    if ((json_int_t)sec != ms / 1000 || !gmtime_r(&sec, &tm) ||
        strftime(out, 25, "%Y-%m-%dT%H:%M:%S", &tm) != 19)
        return -1;
    return snprintf(out + 19, 6, ".%03uZ", (unsigned)((uint64_t)ms % 1000)) == 5 ? 0 : -1;
}

int db_web_save(sqlite3 *db, json_t *val) {
    json_t *chat = json_object_get(val, "chat");
    json_t *turns = json_object_get(chat, "turns");
    json_t *num = json_object_get(chat, "number");
    sqlite3_int64 number = json_integer_value(num);
    size_t len = json_array_size(turns);
    const char *id = web_text(chat, "id"), *title = web_text(chat, "title");
    const char *provider = web_text(chat, "provider"), *model = web_text(chat, "model");
    char created[25], updated[25], stamp[25];
    if (!id || !*id || !title || !provider || !model ||
        !json_is_object(json_object_get(val, "summary")) || !json_is_integer(num) || number < 1 ||
        !len || len > INT32_MAX / 2 || web_stamp(json_object_get(chat, "created"), created) ||
        web_stamp(json_object_get(chat, "updated"), updated))
        return -1;

    json_t *turn = json_array_get(turns, len - 1);
    const char *user = web_text(turn, "user"), *answer = web_text(turn, "answer");
    const char *client = web_text(turn, "client"), *response = web_text(turn, "response");
    if (!user || !answer || !client || !response || web_stamp(json_object_get(turn, "at"), stamp))
        return -1;

    int seq = (int)(2 * (len - 1));
    sqlite3_stmt *stmt = NULL;
    int result = -1;
    // A leading system message is part of the Go log, not a user turn.
    if (sqlite3_prepare_v2(
            db, "SELECT count(*) FROM messages WHERE session_id=?1 AND role='system' AND sequence=0", -1,
            &stmt, NULL) ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) || sqlite3_step(stmt) != SQLITE_ROW)
        goto done;
    int prefix = sqlite3_column_int(stmt, 0);
    sqlite3_finalize(stmt);
    stmt = NULL;
    // Check the stored prefix, never replay it from the incoming payload.
    const char *check =
        "SELECT id=?1 AND number=?2 AND origin='web' AND archived=0, "
        "(SELECT count(*)=?3 AND count(DISTINCT sequence)=?3 AND "
        "count(CASE WHEN sequence>=?4 AND sequence<?3+?4 AND NOT compaction_tail "
        "AND role=CASE (sequence-?4)%2 WHEN 0 THEN 'user' ELSE 'assistant' END THEN 1 END)=?3 "
        "FROM main.messages WHERE session_id=s.id AND sequence>=?4) "
        "FROM main.sessions AS s WHERE id=?1 OR number=?2";
    if (sqlite3_prepare_v2(db, check, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 2, number) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 3, seq) != SQLITE_OK || sqlite3_bind_int(stmt, 4, prefix) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(stmt);
    int fresh = rc == SQLITE_DONE;
    if (fresh ? seq != 0
              : (rc != SQLITE_ROW || !sqlite3_column_int(stmt, 0) || !sqlite3_column_int(stmt, 1) ||
                 sqlite3_step(stmt) != SQLITE_DONE))
        goto done;
    sqlite3_finalize(stmt);
    stmt = NULL;

    if (fresh) {
        const char *insert = "INSERT INTO "
                             "main.sessions(id,number,name,summary,provider,provider_key,model,origin,"
                             "created_at,updated_at) "
                             "VALUES(?1,?2,?3,?3,?4,?4,?5,'web',?6,?7)";
        if (sqlite3_prepare_v2(db, insert, -1, &stmt, NULL) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_int64(stmt, 2, number) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 3, title, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 4, provider, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 5, model, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 6, created, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 7, updated, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_step(stmt) != SQLITE_DONE || sqlite3_changes(db) != 1)
            goto done;
        sqlite3_finalize(stmt);
        stmt = NULL;
    }

    // The caller rolls back the entire save if inserting the pair or updating metadata fails.
    if (db_pair(db, id, seq + prefix, user, answer, stamp, client, response))
        goto done;
    const char *update = "UPDATE main.sessions SET name=?2,model=?3,updated_at=?4, "
                         "last_user_message_at=?5,last_message_at=?5,message_count=?6, "
                         "user_turns=COALESCE(user_turns,0)+1,llm_turns=COALESCE(llm_turns,0)+1, "
                         "transcript_rev=transcript_rev+2 WHERE id=?1";
    if (sqlite3_prepare_v2(db, update, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, title, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 3, model, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 4, updated, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 5, stamp, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int(stmt, 6, seq + 2) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_DONE &&
        sqlite3_changes(db) == 1)
        result = 0;
done:
    sqlite3_finalize(stmt);
    return result;
}
