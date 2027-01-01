#include "internal/app/serve/jobs/runner/events.h"

static int event_write(sqlite3 *db, const char *rid, const char *kind, const char *message,
                       json_t *data, int active_only) {
    if (!db || !rid || !kind)
        return -1;

    char stamp[32];
    js_now(time(NULL), stamp);
    json_t *event =
        json_pack("{s:s,s:s,s:s}", "run_id", rid, "event_type", kind, "created_at", stamp);
    if (!event)
        return -1;
    if ((message && *message && json_object_set_new(event, "message", json_string(message))) ||
        (data && (!json_is_object(data) || json_object_set(event, "data", data)))) {
        json_decref(event);
        return -1;
    }
    char *doc = json_dumps(event, JSON_COMPACT);
    json_decref(event);
    // All structured events have bounded payloads; reject rather than clip.
    if (!doc || (data && strlen(doc) > 1024)) {
        free(doc);
        return -1;
    }

    const char *sql = active_only
                          ? "INSERT INTO events (run, doc) SELECT ?1, ?2 WHERE EXISTS "
                            "(SELECT 1 FROM main.job_runs_v2 WHERE id=?1 AND status='running')"
                          : "INSERT INTO events (run, doc) VALUES (?1, ?2)";
    sqlite3_int64 before = sqlite3_total_changes64(db);
    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 1, rid, -1, SQLITE_STATIC);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 2, doc, -1, SQLITE_STATIC);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    int final_rc = sqlite3_finalize(stmt);
    free(doc);
    // An INSTEAD OF trigger writes the canonical row, which total_changes counts.
    return rc == SQLITE_DONE && final_rc == SQLITE_OK &&
                   (!active_only || sqlite3_total_changes64(db) > before)
               ? 0
               : -1;
}

int js_event(sqlite3 *db, const char *rid, const char *kind, const char *message) {
    return event_write(db, rid, kind, message, NULL, 0);
}

int js_event_data(sqlite3 *db, const char *rid, const char *kind, const char *message,
                  json_t *data) {
    return event_write(db, rid, kind, message, data, 0);
}

int js_event_active(sqlite3 *db, const char *rid, const char *kind, const char *message,
                    json_t *data) {
    return data ? event_write(db, rid, kind, message, data, 1) : -1;
}
