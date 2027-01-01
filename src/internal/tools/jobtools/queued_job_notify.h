#pragma once
#include "internal/app/serve/jobs/jobs.h"

/* Shared with admission: never silently evict a published notice. */
#define QUEUED_JOB_NOTICE_LIMIT 64

/* Register the read-only journal view on the private scheduler connection. */
int queued_job_notify_open(sqlite3 *db);

/* Private scheduler read, after checking the installed server binding.
 * Returns an owned flat array for web history, including [] on no matches. */
json_t *queued_job_notices(sqlite3 *db, json_t *req, int *code);
