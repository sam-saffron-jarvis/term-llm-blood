#include "internal/sqliteutil/store.h"

static const char *const run_required[] = {
    "id",        "job_id",     "attempt",     "trigger",    "scheduled_for", "status",
    "worker_id", "started_at", "finished_at", "exit_code",  "error",         "stdout",
    "stderr",    "thinking",   "response",    "created_at", "updated_at"};

static const char *const event_required[] = {"id",      "run_id", "event_type",
                                             "message", "data",   "created_at"};

static const struct {
    const char *name;
    const char *type;
    const char *def;
} run_optional[] = {{"exit_reason", "TEXT", NULL},     {"truncated", "INTEGER", "0"},
                    {"turn_count", "INTEGER", "0"},    {"input_tokens", "INTEGER", "0"},
                    {"output_tokens", "INTEGER", "0"}, {"session_id", "TEXT", NULL}};

#define JOB_MIGRATION_COUNT(a) (sizeof(a) / sizeof((a)[0]))

static int legacy_columns(sqlite3 *db, const char *query, const char *const *required, size_t count,
                          unsigned *optional) {
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, query, -1, &stmt, NULL) != SQLITE_OK)
        return -1;

    size_t seen = 0;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *name = (const char *)sqlite3_column_text(stmt, 1);
        if (!name || sqlite3_column_int(stmt, 6) != 0)
            break;

        size_t i;
        for (i = 0; i < count; ++i) {
            if (strcmp(name, required[i]) == 0)
                break;
        }
        if (i < count) {
            ++seen;
            continue;
        }
        if (!optional)
            break;
        for (i = 0; i < JOB_MIGRATION_COUNT(run_optional); ++i) {
            if (strcmp(name, run_optional[i].name) == 0)
                break;
        }
        if (i == JOB_MIGRATION_COUNT(run_optional))
            break;

        const char *type = (const char *)sqlite3_column_text(stmt, 2);
        const char *def = (const char *)sqlite3_column_text(stmt, 4);
        const char *want = run_optional[i].def;
        if (!type || sqlite3_stricmp(type, run_optional[i].type) != 0 ||
            sqlite3_column_int(stmt, 3) != (want != NULL) || sqlite3_column_int(stmt, 5) != 0 ||
            (want ? (!def || strcmp(def, want) != 0) : sqlite3_column_type(stmt, 4) != SQLITE_NULL))
            break;
        *optional |= 1u << i;
    }
    int finalized = sqlite3_finalize(stmt);
    return rc == SQLITE_DONE && finalized == SQLITE_OK && seen == count ? 0 : -1;
}

/* An external child would follow the rename and could be deleted by DROP TABLE. */
static int legacy_no_external_children(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    const char *query = "SELECT 1 FROM main.sqlite_schema AS s "
                        "JOIN pragma_foreign_key_list(s.name, 'main') AS f "
                        "WHERE s.type = 'table' AND ("
                        "f.\"table\" COLLATE NOCASE = 'job_run_events_v2' OR "
                        "(f.\"table\" COLLATE NOCASE = 'job_runs_v2' AND "
                        "s.name COLLATE NOCASE <> 'job_run_events_v2')) LIMIT 1";
    if (sqlite3_prepare_v2(db, query, -1, &stmt, NULL) != SQLITE_OK)
        return -1;
    int rc = sqlite3_step(stmt);
    int finalized = sqlite3_finalize(stmt);
    return rc == SQLITE_DONE && finalized == SQLITE_OK ? 0 : -1;
}

#define JOB_MIGRATION_RUN_COPY                                                                                    \
    "id,job_id,attempt,trigger,scheduled_for,status,worker_id,session_id,"                              \
    "started_at,finished_at,exit_code,error,stdout,stderr,thinking,response,exit_reason,"               \
    "truncated,turn_count,input_tokens,output_tokens,created_at,updated_at"
#define JOB_MIGRATION_EVENT_COPY "id,run_id,event_type,message,data,created_at"

static const char legacy_rebuild[] =
    "ALTER TABLE main.job_run_events_v2 RENAME TO job_run_events_v2_old;"
    "ALTER TABLE main.job_runs_v2 RENAME TO job_runs_v2_old;"
    /* Canonical DDL from the pinned Go jobs/schema.go rebuild. */
    "CREATE TABLE main.job_runs_v2 ("
    "id TEXT PRIMARY KEY,"
    "job_id TEXT NOT NULL REFERENCES jobs_v2(id) ON DELETE CASCADE,"
    "attempt INTEGER NOT NULL,"
    "trigger TEXT NOT NULL,"
    "scheduled_for TIMESTAMP NOT NULL,"
    "status TEXT NOT NULL,"
    "worker_id TEXT,"
    "session_id TEXT,"
    "started_at TIMESTAMP,"
    "finished_at TIMESTAMP,"
    "exit_code INTEGER,"
    "error TEXT,"
    "stdout TEXT,"
    "stderr TEXT,"
    "thinking TEXT,"
    "response TEXT,"
    "exit_reason TEXT,"
    "truncated INTEGER NOT NULL DEFAULT 0,"
    "turn_count INTEGER NOT NULL DEFAULT 0,"
    "input_tokens INTEGER NOT NULL DEFAULT 0,"
    "output_tokens INTEGER NOT NULL DEFAULT 0,"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
    ");"
    "INSERT INTO main.job_runs_v2(rowid," JOB_MIGRATION_RUN_COPY ") "
    "SELECT rowid," JOB_MIGRATION_RUN_COPY " FROM main.job_runs_v2_old;"
    "CREATE TABLE main.job_run_events_v2 ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "run_id TEXT NOT NULL REFERENCES job_runs_v2(id) ON DELETE CASCADE,"
    "event_type TEXT NOT NULL,"
    "message TEXT,"
    "data TEXT,"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
    ");"
    "INSERT INTO main.job_run_events_v2(" JOB_MIGRATION_EVENT_COPY ") "
    "SELECT " JOB_MIGRATION_EVENT_COPY " FROM main.job_run_events_v2_old;"
    /* Keep IDs retired by deletion reserved after rebuilding AUTOINCREMENT. */
    "INSERT INTO main.sqlite_sequence(name,seq) "
    "SELECT 'job_run_events_v2',seq FROM main.sqlite_sequence "
    "WHERE name='job_run_events_v2_old' AND NOT EXISTS "
    "(SELECT 1 FROM main.sqlite_sequence WHERE name='job_run_events_v2');"
    "UPDATE main.sqlite_sequence SET seq=max(seq,coalesce("
    "(SELECT seq FROM main.sqlite_sequence WHERE name='job_run_events_v2_old'),seq)) "
    "WHERE name='job_run_events_v2';"
    "DROP TABLE main.job_run_events_v2_old;"
    "DROP TABLE main.job_runs_v2_old;";

int db_legacy_jobs(sqlite3 *db) {
    unsigned optional = 0;
    if (db_table(db, "jobs_v2_schema_version") != 0 || db_table(db, "jobs_v2") != 1 ||
        db_table(db, "job_runs_v2") != 1 || db_table(db, "job_run_events_v2") != 1 ||
        legacy_columns(db, "PRAGMA main.table_xinfo('job_runs_v2')", run_required,
                       JOB_MIGRATION_COUNT(run_required), &optional) != 0 ||
        legacy_columns(db, "PRAGMA main.table_xinfo('job_run_events_v2')", event_required,
                       JOB_MIGRATION_COUNT(event_required), NULL) != 0 ||
        legacy_no_external_children(db) != 0)
        return -1;

    for (size_t i = 0; i < JOB_MIGRATION_COUNT(run_optional); ++i) {
        if (optional & (1u << i))
            continue;
        char *sql =
            sqlite3_mprintf("ALTER TABLE main.job_runs_v2 ADD COLUMN \"%w\" %s%s", run_optional[i].name,
                            run_optional[i].type, run_optional[i].def ? " NOT NULL DEFAULT 0" : "");
        if (!sql)
            return -1;
        int rc = db_exec(db, sql);
        sqlite3_free(sql);
        if (rc != 0)
            return -1;
    }

    if (db_exec(db, legacy_rebuild) != 0 || db_job_indexes(db) != 0)
        return -1;
    return db_job_marker(db);
}
