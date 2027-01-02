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

/* A handover commits the input and boundary before the replacement POST.
 * Completion then appends only the answer to that exact response. */
static int web_switch_row(sqlite3 *db, const char *id, int seq, const char *role,
                          const char *text, const char *stamp, const char *client,
                          const char *response, int ordinal) {
    sqlite3_stmt *s = NULL;
    static const char sql[] =
        "INSERT INTO main.messages(session_id,role,parts,text_content,duration_ms,created_at,"
        "sequence,compaction_tail,client_message_id,response_id,assistant_segment_ordinal) "
        "VALUES(?1,?2,json_array(json_object('Type','text','Text',?3)),?3,0,?4,?5,0,?6,?7,?8)";
    int ok = sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
        sqlite3_bind_text(s, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(s, 2, role, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(s, 3, text, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(s, 4, stamp, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int(s, 5, seq) == SQLITE_OK &&
        sqlite3_bind_text(s, 6, client, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(s, 7, response, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int(s, 8, ordinal) == SQLITE_OK && sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    return ok ? 0 : -1;
}

int db_web_save(sqlite3 *db, json_t *val) {
    json_t *chat = json_object_get(val, "chat");
    json_t *turns = json_object_get(chat, "turns");
    json_t *num = json_object_get(chat, "number");
    sqlite3_int64 number = json_integer_value(num);
    size_t len = json_array_size(turns);
    const char *id = web_text(chat, "id"), *title = web_text(chat, "title");
    const char *provider = web_text(chat, "provider"), *model = web_text(chat, "model");
    const char *effort = web_text(chat, "effort"), *display = web_text(chat, "display");
    char created[25], updated[25], stamp[25];
    if (!id || !*id || !title || !provider || !model ||
        !json_is_object(json_object_get(val, "summary")) || !json_is_integer(num) || number < 1 ||
        !len || len > INT32_MAX / 2 || web_stamp(json_object_get(chat, "created"), created) ||
        web_stamp(json_object_get(chat, "updated"), updated))
        return -1;

    json_t *turn = json_array_get(turns, len - 1);
    const char *marker = web_text(turn, "marker");
    int switching = marker && *marker;
    int finalizing = json_is_true(json_object_get(val, "finish_switch"));
    const char *user = web_text(turn, "user"), *answer = web_text(turn, "answer");
    const char *client = web_text(turn, "client"), *response = web_text(turn, "response");
    if (!user || !answer || !client || !response || web_stamp(json_object_get(turn, "at"), stamp))
        return -1;

    sqlite3_stmt *stmt = NULL;
    int result = -1;
    int next_seq = 0;
    const char *check =
        "SELECT id=?1 AND number=?2 AND COALESCE(archived,0)=0, "
        "(SELECT COALESCE(MAX(sequence),-1)+1 FROM main.messages WHERE session_id=s.id) "
        "FROM main.sessions AS s WHERE id=?1 OR number=?2";
    if (sqlite3_prepare_v2(db, check, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 2, number) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(stmt);
    int fresh = rc == SQLITE_DONE;
    if (fresh) {
        if (len != 1 || finalizing)
            goto done;
        next_seq = 0;
    } else {
        if (rc != SQLITE_ROW || !sqlite3_column_int(stmt, 0))
            goto done;
        next_seq = sqlite3_column_int(stmt, 1);
        if (next_seq < 0 || sqlite3_step(stmt) != SQLITE_DONE)
            goto done;
    }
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
    // Go's messages_count_ai trigger maintains sessions.message_count automatically.
    if (finalizing) {
        static const char last[] = "SELECT 1 FROM main.messages WHERE session_id=?1 AND "
            "sequence=?2 AND role='event' AND response_id=?3 AND text_content=?4";
        if (!switching || sqlite3_prepare_v2(db, last, -1, &stmt, NULL) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_int(stmt, 2, next_seq - 1) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 3, response, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(stmt, 4, marker, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_step(stmt) != SQLITE_ROW)
            goto done;
        sqlite3_finalize(stmt);
        stmt = NULL;
        if (web_switch_row(db, id, next_seq, "assistant", answer, stamp, "", response, 0))
            goto done;
    } else if (switching) {
        if (web_switch_row(db, id, next_seq, "user", user, stamp, client, response, -1) ||
            web_switch_row(db, id, next_seq + 1, "event", marker, stamp, "", response, -1))
            goto done;
    } else if (db_pair(db, id, next_seq, user, answer, stamp, client, response)) {
        goto done;
    }
    const char *update = "UPDATE main.sessions SET name=?2,model=?3,updated_at=?4, "
                         "last_user_message_at=?5,last_message_at=?5, "
                         "user_turns=COALESCE(user_turns,0)+CASE WHEN ?7 THEN 0 ELSE 1 END,"
                         "llm_turns=COALESCE(llm_turns,0)+CASE WHEN ?8 THEN 0 ELSE 1 END, "
                         "provider=CASE WHEN ?8 THEN ?10 ELSE provider END,"
                         "provider_key=CASE WHEN ?8 THEN ?6 ELSE provider_key END,"
                         "reasoning_effort=CASE WHEN ?8 THEN ?9 ELSE reasoning_effort END,"
                         "reasoning_mode=CASE WHEN ?8 THEN '' ELSE reasoning_mode END,"
                         "last_total_tokens=CASE WHEN ?8 THEN 0 ELSE last_total_tokens END,"
                         "last_message_count=CASE WHEN ?8 THEN 0 ELSE last_message_count END,"
                         "last_context_window=CASE WHEN ?8 THEN 0 ELSE last_context_window END,"
                         "last_model_selection=CASE WHEN ?8 THEN '' ELSE last_model_selection END,"
                         "transcript_rev=transcript_rev+CASE WHEN ?7 THEN 1 ELSE 2 END WHERE id=?1";
    if (sqlite3_prepare_v2(db, update, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, title, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 3, model, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 4, updated, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 5, stamp, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 6, provider, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int(stmt, 7, finalizing) == SQLITE_OK &&
        sqlite3_bind_int(stmt, 8, switching && !finalizing) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 9, effort ? effort : "", -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 10, display && *display ? display : provider, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 1)
        result = 0;
done:
    sqlite3_finalize(stmt);
    return result;
}
