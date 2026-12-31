#pragma once
#include "js.h"
int d22_exec(sqlite3 *, const char *);
int d22_table(sqlite3 *, const char *);
int d22_fresh(sqlite3 *, const char *);
int d22_current(sqlite3 *, const char *);
int d22_num(sqlite3 *, const char *);
int d22_integrity(sqlite3 *);
int d22_register_time(sqlite3 *);
int d22_job_version(sqlite3 *);
int d22_legacy_jobs(sqlite3 *);
int d22_private_jobs(sqlite3 *);
int d22_job_indexes(sqlite3 *);
int d22_job_marker(sqlite3 *);
int d22_put_job(sqlite3 *, json_t *, time_t);
int d22_put_run(sqlite3 *, json_t *);
int d22_jobs_view(sqlite3 *);
int d22_runs_view(sqlite3 *);
int d22_events_view(sqlite3 *);
int d22_scheduler(sqlite3 *);
int d22_pair(sqlite3 *, const char *, int, const char *, const char *, const char *, const char *,
             const char *);
int d22_web_save(sqlite3 *, json_t *);
int d22_web_old(sqlite3 *);
json_t *d22_web_read(sqlite3 *, const char *);
json_t *d22_web_list(sqlite3 *);
int d22_session_rows(sqlite3 *);
int d22_session_rows_selected(sqlite3 *, sqlite3_int64 number);
int d22_projection(sqlite3 *);
/* Requires validated Go schema and registered d22_time. Zero may mean no pairs. */
int d22_projection_selected(sqlite3 *, sqlite3_int64 number);
int d22_flush(sqlite3 *, const char *);
int d22_web_open(sqlite3 *);
int d22_proxy_old(sqlite3 *, int64_t);
int d22_grant_insert(sqlite3 *, const char *, json_t *);
json_t *d22_lookup(sqlite3 *, const char *);
json_t *d22_callers(sqlite3 *);
int d22_proxy(sqlite3 *, json_t *, const char *, int64_t *);
int d22_copy(const char *, const char *, const char *);
int d22_job_schema(sqlite3 *);
int d22_shape(sqlite3 *, const char *);
int d22_current_routes(sqlite3 *,json_t *);
