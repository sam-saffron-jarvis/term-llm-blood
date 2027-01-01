#pragma once
#include "internal/app/serve/jobs/jobs.h"

// Scheduler-side reader for one named-agent actor. Initialize to {0} at launch.
// A complete wire record must fit in one small pipe write, including newline.
enum { NAMED_JOB_EVENT_LINE_CAP = 256, NAMED_JOB_EVENT_COUNT_CAP = 64 };
typedef struct {
    char line[NAMED_JOB_EVENT_LINE_CAP];
    size_t used;
    unsigned count, calls, active_call, requests, turns;
} NamedJobEvents;

// Call with nonblocking fd, only before a run is terminal. Returns 0 on EAGAIN,
// 1 on clean EOF, -1 on an invalid/incomplete frame, limit, or persistence
// error.
int named_job_events_drain(NamedJobEvents *, int fd, sqlite3 *, const char *rid);

// Borrowed, bounded object payload. Only the running variant accepts actor
// progress; the scheduler owns queued/running/cancel/terminal lifecycle events.
int js_event_data(sqlite3 *, const char *rid, const char *kind, const char *message, json_t *data);
int js_event_active(sqlite3 *, const char *rid, const char *kind, const char *message,
                    json_t *data);
