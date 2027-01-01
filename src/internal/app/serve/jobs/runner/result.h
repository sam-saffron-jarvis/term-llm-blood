#pragma once
#include "internal/app/serve/jobs/jobs.h"

/* Named job result and owner/worker recovery. Caller holds the write transaction. */
int js_finish_llm(sqlite3 *, json_t *, const char *, int, const char *, const char *, int);
int js_interrupt(sqlite3 *, json_t *);

/* Shared UTF-8 repair for bounded child output. */
json_t *js_output(const char *);
