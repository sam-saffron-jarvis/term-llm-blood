#include "internal/app/serve/jobs/jobs.h"

json_t *js_queue(sqlite3 *db, json_t *job, const char *why, time_t scheduled) {
    if (!json_is_true(json_object_get(job, "enabled")))
        return NULL;

    const char *job_id = js_text(job, "id");
    char run_id[40];
    if (!*job_id || !why || !*why || js_id("run_", run_id) != 0)
        return NULL;

    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db,
                           "SELECT 1 FROM runs WHERE id = ?1 OR (job = ?2 AND "
                           "status IN ('queued','claimed','running','cancel_requested')) LIMIT 1",
                           -1, &stmt, NULL) != SQLITE_OK)
        return NULL;
    int rc = sqlite3_bind_text(stmt, 1, run_id, -1, SQLITE_TRANSIENT);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 2, job_id, -1, SQLITE_TRANSIENT);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    sqlite3_finalize(stmt);
    if (rc != SQLITE_DONE)
        return NULL;

    char now[32], scheduled_for[32];
    js_now(time(NULL), now);
    js_now(scheduled, scheduled_for);
    json_t *run = json_pack("{s:s,s:s,s:i,s:s,s:s,s:s,s:s,s:s}", "id", run_id, "job_id", job_id,
                            "attempt", 1, "trigger", why, "scheduled_for", scheduled_for, "status",
                            "queued", "created_at", now, "updated_at", now);
    if (!run)
        return NULL;

    const char *message = strcmp(why, "manual") == 0     ? "manual run queued"
                          : strcmp(why, "schedule") == 0 ? "scheduled run queued"
                                                         : "run queued";
    if (js_put(db, "runs", run, 0) != 0 || js_event(db, run_id, "queued", message) != 0) {
        json_decref(run);
        return NULL;
    }
    return run;
}
