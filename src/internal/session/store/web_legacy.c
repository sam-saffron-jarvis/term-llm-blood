#define _POSIX_C_SOURCE 200809L
#include "internal/sqliteutil/store.h"
#include <limits.h>

static const char *wold_text(json_t *obj, const char *key) {
    json_t *v = json_object_get(obj, key);
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : NULL;
}

static int wold_stamp(json_t *value, char out[25]) {
    json_int_t ms = json_integer_value(value);
    if (!json_is_integer(value) || ms < 0 || ms > 253402300799999LL)
        return -1;
    time_t sec = (time_t)(ms / 1000);
    struct tm tm;
    if ((json_int_t)sec != ms / 1000 || !gmtime_r(&sec, &tm))
        return -1;
    if (strftime(out, 20, "%Y-%m-%dT%H:%M:%S", &tm) != 19)
        return -1;
    return snprintf(out + 19, 6, ".%03dZ", (int)(ms % 1000)) == 5 ? 0 : -1;
}

static int wold_bind(sqlite3_stmt *s, int col, const char *value) {
    return sqlite3_bind_text(s, col, value, -1, SQLITE_TRANSIENT);
}

static int wold_col_is(sqlite3_stmt *s, int col, const char *value) {
    const unsigned char *text = sqlite3_column_text(s, col);
    size_t n = strlen(value);
    return text && (size_t)sqlite3_column_bytes(s, col) == n && !memcmp(text, value, n);
}

static int wold_check_pairs(sqlite3 *db, const char *sid, json_t *turns) {
    sqlite3_stmt *s = NULL;
    int rc = -1;
    if (sqlite3_prepare_v2(db,
                           "SELECT sequence,role,client_message_id,response_id,id FROM main.messages "
                           "WHERE session_id=?1 ORDER BY sequence",
                           -1, &s, NULL) != SQLITE_OK ||
        wold_bind(s, 1, sid))
        goto out;
    size_t i;
    json_t *turn;
    json_array_foreach(turns, i, turn) {
        if (sqlite3_step(s) != SQLITE_ROW || sqlite3_column_int64(s, 0) != (sqlite3_int64)i * 2 ||
            !wold_col_is(s, 1, "user") || !wold_col_is(s, 2, wold_text(turn, "client")) ||
            sqlite3_column_int64(s, 4) <= 0)
            goto out;
        if (sqlite3_step(s) != SQLITE_ROW || sqlite3_column_int64(s, 0) != (sqlite3_int64)i * 2 + 1 ||
            !wold_col_is(s, 1, "assistant") || !wold_col_is(s, 3, wold_text(turn, "response")) ||
            sqlite3_column_int64(s, 4) <= 0)
            goto out;
    }
    if (sqlite3_step(s) == SQLITE_DONE)
        rc = 0;
out:
    sqlite3_finalize(s);
    return rc;
}

static int wold_chat(sqlite3 *db, sqlite3_stmt *row) {
    if (sqlite3_column_type(row, 0) != SQLITE_TEXT || sqlite3_column_type(row, 1) != SQLITE_INTEGER ||
        sqlite3_column_type(row, 2) != SQLITE_TEXT || sqlite3_column_type(row, 3) != SQLITE_TEXT ||
        sqlite3_column_type(row, 4) != SQLITE_INTEGER)
        return -1;
    sqlite3_int64 number = sqlite3_column_int64(row, 1);
    sqlite3_int64 updated_ms = sqlite3_column_int64(row, 4);
    const char *summary_text = (const char *)sqlite3_column_text(row, 2);
    const char *history_text = (const char *)sqlite3_column_text(row, 3);
    json_t *summary = summary_text ? json_loadb(summary_text, sqlite3_column_bytes(row, 2),
                                                JSON_REJECT_DUPLICATES, NULL)
                                   : NULL;
    json_t *chat = history_text ? json_loadb(history_text, sqlite3_column_bytes(row, 3),
                                             JSON_REJECT_DUPLICATES, NULL)
                                : NULL;
    json_t *turns = json_object_get(chat, "turns");
    size_t count = json_array_size(turns);
    const char *sid = wold_text(chat, "id"), *title = wold_text(chat, "title");
    const char *provider = wold_text(chat, "provider"), *model = wold_text(chat, "model");
    const char *last = wold_text(summary, "last");
    sqlite3_stmt *s = NULL;
    json_t *responses = NULL;
    char created[25], updated[25], last_at[25];
    int rc = -1;

    if (json_object_size(chat) != 8 || json_object_size(summary) != 9 || !sid || !*sid || !title ||
        !provider || !model || !last || !wold_col_is(row, 0, sid) || number < 1 ||
        json_integer_value(json_object_get(chat, "number")) != number ||
        updated_ms != json_integer_value(json_object_get(chat, "updated")) || !json_is_array(turns) ||
        count > INT_MAX / 2 || !json_is_integer(json_object_get(summary, "count")) ||
        json_integer_value(json_object_get(summary, "count")) != (json_int_t)count ||
        wold_stamp(json_object_get(chat, "created"), created) ||
        wold_stamp(json_object_get(chat, "updated"), updated))
        goto out;
    const char *keys[] = {"id", "number", "provider", "model", "title", "created", "updated"};
    for (size_t i = 0; i < sizeof keys / sizeof *keys; i++) {
        json_t *a = json_object_get(chat, keys[i]), *b = json_object_get(summary, keys[i]);
        if (!a || !b || !json_equal(a, b))
            goto out;
    }

    responses = json_object();
    if (!responses || (!count && *last))
        goto out;
    size_t i;
    json_t *turn;
    json_array_foreach(turns, i, turn) {
        const char *client = wold_text(turn, "client"), *response = wold_text(turn, "response");
        if (json_object_size(turn) != 5 || !wold_text(turn, "user") || !wold_text(turn, "answer") ||
            !client || strlen(client) > 256 || !response || !*response ||
            json_object_get(responses, response) || json_object_set(responses, response, json_true()) ||
            (i + 1 == count && strcmp(response, last)) ||
            wold_stamp(json_object_get(turn, "at"), last_at))
            goto out;
    }

    if (sqlite3_prepare_v2(db,
                           "INSERT INTO "
                           "main.sessions(id,number,name,summary,provider,provider_key,model,origin,"
                           "created_at,updated_at,"
                           "last_user_message_at,last_message_at,user_turns,llm_turns,transcript_rev) "
                           "VALUES(?1,?2,?3,?3,?4,?4,?5,'web',?6,?7,?8,?8,?9,?9,?9*2)",
                           -1, &s, NULL) != SQLITE_OK ||
        wold_bind(s, 1, sid) || sqlite3_bind_int64(s, 2, number) || wold_bind(s, 3, title) ||
        wold_bind(s, 4, provider) || wold_bind(s, 5, model) || wold_bind(s, 6, created) ||
        wold_bind(s, 7, updated) || (count ? wold_bind(s, 8, last_at) : sqlite3_bind_null(s, 8)) ||
        sqlite3_bind_int64(s, 9, (sqlite3_int64)count) || sqlite3_step(s) != SQLITE_DONE ||
        sqlite3_changes(db) != 1)
        goto out;
    sqlite3_finalize(s);
    s = NULL;

    json_array_foreach(turns, i, turn) {
        char stamp[25];
        if (wold_stamp(json_object_get(turn, "at"), stamp) ||
            db_pair(db, sid, (int)(2 * i), wold_text(turn, "user"), wold_text(turn, "answer"), stamp,
                     wold_text(turn, "client"), wold_text(turn, "response")))
            goto out;
    }
    if (wold_check_pairs(db, sid, turns))
        goto out;
    if (sqlite3_prepare_v2(db, "UPDATE main.sessions SET message_count=?2 WHERE id=?1", -1, &s, NULL) !=
            SQLITE_OK ||
        wold_bind(s, 1, sid) || sqlite3_bind_int64(s, 2, (sqlite3_int64)count * 2) ||
        sqlite3_step(s) != SQLITE_DONE || sqlite3_changes(db) != 1)
        goto out;
    rc = 0;
out:
    sqlite3_finalize(s);
    json_decref(responses);
    json_decref(chat);
    json_decref(summary);
    return rc;
}

int db_web_old(sqlite3 *db) {
    int chats = db_table(db, "chats"), admitted = db_table(db, "admitted");
    if (chats < 0 || admitted < 0)
        return -1;
    sqlite3_stmt *s = NULL;
    if (chats) {
        if (sqlite3_prepare_v2(db, "SELECT id,n,summary,history,updated FROM main.chats ORDER BY n", -1,
                               &s, NULL) != SQLITE_OK) {
            sqlite3_finalize(s);
            return -1;
        }
        int rc;
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            if (wold_chat(db, s))
                break;
        }
        sqlite3_finalize(s);
        if (rc != SQLITE_DONE)
            return -1;
    }
    if (admitted) {
        if (sqlite3_prepare_v2(db,
                               "SELECT 1 FROM main.admitted WHERE typeof(client)<>'text' "
                               "OR length(CAST(client AS BLOB)) NOT BETWEEN 1 AND 256 OR "
                               "instr(client,char(0))>0 LIMIT 1",
                               -1, &s, NULL) != SQLITE_OK) {
            sqlite3_finalize(s);
            return -1;
        }
        int rc = sqlite3_step(s);
        sqlite3_finalize(s);
        if (rc != SQLITE_DONE || db_exec(db, "INSERT INTO main.metadata(key,value) SELECT "
                                              "'blood.web.admit.'||client,'1' FROM main.admitted"))
            return -1;
    }
    if (chats && admitted)
        return db_exec(db, "DROP TABLE main.chats; DROP TABLE main.admitted");
    if (chats)
        return db_exec(db, "DROP TABLE main.chats");
    if (admitted)
        return db_exec(db, "DROP TABLE main.admitted");
    return 0;
}
