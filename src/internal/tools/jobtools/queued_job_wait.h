#pragma once
#include "internal/app/serve/jobs/jobs.h"

/* Private scheduler RPC: one read-only snapshot of at most eight exact IDs. */
json_t *wait_for_jobs_snapshot(sqlite3 *, json_t *, int *);
