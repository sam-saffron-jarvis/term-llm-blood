#pragma once
#include "internal/app/serve/jobs/jobs.h"

/* Private scheduler store opener. Only its owning process holds the lock. */
sqlite3 *js_open_store(const char *leaf, int (*recover)(sqlite3 *));

/* Only reachable over the installed-profile scheduler socket, not js_dispatch. */
sqlite3 *queued_job_open(const char *file, const char *parent, const char *workspace);
json_t *queued_job_dispatch(sqlite3 *, json_t *, int *);
int queued_job_launch_allowed(sqlite3 *, json_t *job, const char *cfg);

/* Full native run document, pinned by its owned job or run ID. */
json_t *queued_job_owned_run(sqlite3 *, const char *session, const char *agent, const char *id, int *error);
