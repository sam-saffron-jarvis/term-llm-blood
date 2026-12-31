#include "js.h"

int js_event(sqlite3 *db, const char *rid, const char *kind, const char *message) {
    if (!db || !rid || !kind)
        return -1;

    char stamp[32];
    js_now(time(NULL), stamp);
    json_t *event = json_pack("{s:s,s:s,s:s}", "run_id", rid, "event_type", kind, "created_at", stamp);
    if (!event)
        return -1;
    if (message && *message && json_object_set_new(event, "message", json_string(message)) != 0) {
        json_decref(event);
        return -1;
    }
    char *doc = json_dumps(event, JSON_COMPACT);
    json_decref(event);
    if (!doc)
        return -1;

    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_prepare_v2(db, "INSERT INTO events (run, doc) VALUES (?, ?)", -1, &stmt, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 1, rid, -1, SQLITE_STATIC);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 2, doc, -1, SQLITE_STATIC);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    int final_rc = sqlite3_finalize(stmt);
    free(doc);
    return rc == SQLITE_DONE && final_rc == SQLITE_OK ? 0 : -1;
}
