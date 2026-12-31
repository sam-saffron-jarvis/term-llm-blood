#include "js.h"

int js_recover(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    json_t *stale = json_array();
    int result = -1;
    if (!stale)
        return -1;
    if (sqlite3_prepare_v2(db,
                           "SELECT id, doc, status FROM runs "
                           "WHERE status IN ('running','claimed','cancel_requested') ORDER BY rowid",
                           -1, &stmt, NULL) != SQLITE_OK)
        goto done;

    /* Finish reading before js_put modifies the runs table. */
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *id = (const char *)sqlite3_column_text(stmt, 0);
        const char *doc = (const char *)sqlite3_column_text(stmt, 1);
        const char *old_status = (const char *)sqlite3_column_text(stmt, 2);
        json_t *run = doc ? json_loads(doc, 0, NULL) : NULL;
        const char *status =
            old_status && !strcmp(old_status, "cancel_requested") ? "cancelled" : "failed";
        if (!id || !*id || !old_status || !json_is_object(run) || strcmp(id, js_text(run, "id")) ||
            json_object_set_new(run, "status", json_string(status))) {
            json_decref(run);
            goto done;
        }
        if (json_array_append_new(stale, run))
            goto done;
    }
    if (rc != SQLITE_DONE)
        goto done;
    rc = sqlite3_finalize(stmt);
    stmt = NULL;
    if (rc != SQLITE_OK)
        goto done;

    char finished_at[32];
    js_now(time(NULL), finished_at);
    size_t i;
    json_t *run;
    json_array_foreach(stale, i, run) {
        if (json_object_set_new(run, "finished_at", json_string(finished_at)) ||
            json_object_set_new(run, "error", json_string("interrupted")) ||
            js_put(db, "runs", run, 0) || js_event(db, js_text(run, "id"), "finished", "interrupted"))
            goto done;
    }
    result = 0;
done:
    sqlite3_finalize(stmt);
    json_decref(stale);
    return result;
}
