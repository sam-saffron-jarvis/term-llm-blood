#pragma once
#include <stdbool.h>
#include "internal/app/serve/jobs/jobs.h"
int db_exec(sqlite3 *, const char *);
int db_table(sqlite3 *, const char *);
int db_fresh(sqlite3 *, const char *);
int db_current(sqlite3 *, const char *);
int db_num(sqlite3 *, const char *);
int db_integrity(sqlite3 *);
int db_register_timestamp(sqlite3 *);
int db_job_version(sqlite3 *);
int db_legacy_jobs(sqlite3 *);
int db_private_jobs(sqlite3 *);
int db_job_indexes(sqlite3 *);
int db_job_marker(sqlite3 *);
int db_put_job(sqlite3 *, json_t *, time_t);
int db_put_run(sqlite3 *, json_t *);
int db_jobs_view(sqlite3 *);
int db_runs_view(sqlite3 *);
int db_events_view(sqlite3 *);
int db_scheduler(sqlite3 *);
int db_pair(sqlite3 *, const char *, int, const char *, const char *, const char *, const char *,
             const char *);
int db_web_save(sqlite3 *, json_t *);
int db_web_old(sqlite3 *);
json_t *db_web_read(sqlite3 *, const char *);
json_t *db_web_list_filtered(sqlite3 *, json_t *, json_t *);
json_t *db_web_search(sqlite3 *, int, json_t *);
json_t *db_web_mutate(sqlite3 *, int, json_t *);
json_t *db_web_attention_list(sqlite3 *, json_t *, json_t *);
json_t *db_web_attention_write(sqlite3 *, json_t *, json_t *);
json_t *db_web_push_sub(sqlite3 *, int, json_t *);
json_t *db_web_push_presence(sqlite3 *, json_t *);
json_t *db_web_push_deliver(sqlite3 *, int, json_t *);
json_t *db_web_session_workspace(sqlite3 *, json_t *, json_t *);
json_t *db_web_preview(sqlite3 *, const char *id);
int db_session_rows(sqlite3 *);
int db_session_rows_for_id(sqlite3 *, const char *id);
int db_session_rows_selected(sqlite3 *, sqlite3_int64 number);
int db_projection(sqlite3 *);
int db_projection_empty(sqlite3 *);
int db_projection_for_id(sqlite3 *, const char *id);
int db_projection_for_show(sqlite3 *, const char *selector, bool recovery);
int db_projection_for_list(sqlite3 *, json_t *in);
/* Requires validated Go schema and registered db_timestamp. Zero may mean no pairs. */
int db_projection_selected(sqlite3 *, sqlite3_int64 number);
int db_flush(sqlite3 *, const char *);
int db_flush_with_start(sqlite3 *, const char *, json_t *, json_t *, bool);
int db_switch_write(sqlite3 *, const char *id, const char *marker);
int db_web_open(sqlite3 *);
int db_proxy_old(sqlite3 *, int64_t);
int db_grant_insert(sqlite3 *, const char *, json_t *);
json_t *db_caller_lookup(sqlite3 *, const char *);
json_t *db_callers(sqlite3 *);
int db_proxy(sqlite3 *, json_t *, const char *, int64_t *);
int db_copy(const char *, const char *, const char *);
int db_job_schema(sqlite3 *);
int db_shape(sqlite3 *, const char *);
int db_objects_match(sqlite3 *, const char *);
int db_current_routes(sqlite3 *,json_t *);
/* Disable extension loading, or confirm that SQLite was built without it. */
static inline int db_extensions_off(sqlite3 *db) {
    int enabled = 1;
    return sqlite3_compileoption_used("OMIT_LOAD_EXTENSION") ||
           (sqlite3_db_config(db, SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, 0, &enabled) == SQLITE_OK && !enabled);
}
