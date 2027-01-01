#include "internal/app/serve/jobs/runner/result.h"

int js_recover(sqlite3 *db) {
    /* js_open owns the transaction, so all recovered results and their
     * terminal events commit together. Queued work never started and is
     * intentionally left untouched. */
    for (;;) {
        sqlite3_stmt *stmt = NULL;
        if (sqlite3_prepare_v2(db,
                               "SELECT doc FROM runs WHERE status IN "
                               "('running','claimed','cancel_requested') ORDER BY rowid LIMIT 1",
                               -1, &stmt, NULL) != SQLITE_OK)
            return -1;
        int rc = sqlite3_step(stmt);
        const char *doc = rc == SQLITE_ROW ? (const char *)sqlite3_column_text(stmt, 0) : NULL;
        json_t *run = doc ? json_loads(doc, JSON_REJECT_DUPLICATES, NULL) : NULL;
        int end = sqlite3_finalize(stmt);
        if (rc == SQLITE_DONE && end == SQLITE_OK)
            return 0;
        int result = end == SQLITE_OK && json_is_object(run) ? js_interrupt(db, run) : -1;
        json_decref(run);
        if (result)
            return -1;
    }
}
