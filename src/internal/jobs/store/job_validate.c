#include "internal/sqliteutil/store.h"

static int job_columns(sqlite3 *db, const char *table, const char *const *columns) {
    char sql[128];
    sqlite3_stmt *stmt = NULL;
    uint32_t seen = 0;
    unsigned count = 0;
    int rc;

    while (columns[count])
        ++count;
    if (db_table(db, table) != 1)
        return -1;
    sqlite3_snprintf(sizeof(sql), sql, "PRAGMA main.table_info(%Q)", table);
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return -1;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *name = (const char *)sqlite3_column_text(stmt, 1);
        if (!name)
            break;
        for (unsigned i = 0; i < count; ++i) {
            if (sqlite3_stricmp(name, columns[i]) == 0) {
                seen |= UINT32_C(1) << i;
                break;
            }
        }
    }
    sqlite3_finalize(stmt);
    return rc == SQLITE_DONE && seen == (UINT32_C(1) << count) - 1 ? 0 : -1;
}

static int job_has_by_id_index(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    int found = 0;

    if (sqlite3_prepare_v2(db, "PRAGMA main.index_list('job_runs_v2')", -1, &stmt, NULL) != SQLITE_OK)
        return 0;
    while (sqlite3_step(stmt) == SQLITE_ROW) {
        const char *name = (const char *)sqlite3_column_text(stmt, 1);
        if (name && sqlite3_stricmp(name, "idx_job_runs_v2_summary_by_id") == 0 &&
            sqlite3_column_int(stmt, 4) == 0) {
            found = 1;
            break;
        }
    }
    sqlite3_finalize(stmt);
    if (!found)
        return 0;

    if (sqlite3_prepare_v2(db, "PRAGMA main.index_info('idx_job_runs_v2_summary_by_id')", -1, &stmt,
                           NULL) != SQLITE_OK)
        return 0;
    found = 0;
    while (sqlite3_step(stmt) == SQLITE_ROW) {
        if (sqlite3_column_int(stmt, 0) == 0) {
            const char *name = (const char *)sqlite3_column_text(stmt, 2);
            found = name && sqlite3_stricmp(name, "id") == 0;
            break;
        }
    }
    sqlite3_finalize(stmt);
    return found;
}

int db_job_version(sqlite3 *db) {
    static const char *const marker[] = {"id", "version", NULL};
    static const char *const jobs[] = {"id",
                                       "name",
                                       "enabled",
                                       "runner_type",
                                       "runner_config",
                                       "trigger_type",
                                       "trigger_config",
                                       "schedule_timezone",
                                       "concurrency_policy",
                                       "max_concurrent_runs",
                                       "retry_policy",
                                       "timeout_seconds",
                                       "misfire_policy",
                                       "labels",
                                       "next_run_at",
                                       "created_at",
                                       "updated_at",
                                       NULL};
    static const char *const runs[] = {
        "id",         "job_id",       "attempt",       "trigger",     "scheduled_for", "status",
        "worker_id",  "session_id",   "started_at",    "finished_at", "exit_code",     "error",
        "stdout",     "stderr",       "thinking",      "response",    "exit_reason",   "truncated",
        "turn_count", "input_tokens", "output_tokens", "created_at",  "updated_at",    NULL};
    static const char *const events[] = {"id",   "run_id",     "event_type", "message",
                                         "data", "created_at", NULL};
    sqlite3_stmt *stmt = NULL;
    int version = -1;

    if (job_columns(db, "jobs_v2_schema_version", marker) != 0 ||
        job_columns(db, "jobs_v2", jobs) != 0 || job_columns(db, "job_runs_v2", runs) != 0 ||
        job_columns(db, "job_run_events_v2", events) != 0)
        return -1;

    if (sqlite3_prepare_v2(db, "SELECT id, version FROM main.jobs_v2_schema_version", -1, &stmt, NULL) !=
        SQLITE_OK)
        return -1;
    if (sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_INTEGER &&
        sqlite3_column_int64(stmt, 0) == 1 && sqlite3_column_type(stmt, 1) == SQLITE_INTEGER) {
        sqlite3_int64 value = sqlite3_column_int64(stmt, 1);
        if ((value == 1 || value == 2) && sqlite3_step(stmt) == SQLITE_DONE)
            version = (int)value;
    }
    sqlite3_finalize(stmt);
    if (version == 2 && !job_has_by_id_index(db))
        return -1;
    return version;
}
