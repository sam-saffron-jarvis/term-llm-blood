#pragma once
#include "js.h"

// Scheduler-side reader for one named-agent actor. Initialize to {0} at launch.
// A complete wire record must fit in one small pipe write, including newline.
enum { B7A_EVENT_LINE_CAP = 256, B7A_EVENT_COUNT_CAP = 64 };
typedef struct {
    char line[B7A_EVENT_LINE_CAP];
    size_t used;
    unsigned count, calls, active_call, requests, turns;
} B7aEvents;

// Call with nonblocking fd, only before a run is terminal. Returns 0 on EAGAIN,
// 1 on clean EOF, -1 on an invalid/incomplete frame, limit, or persistence
// error.
int b7a_events_drain(B7aEvents *, int fd, sqlite3 *, const char *rid);

// Borrowed, bounded object payload. Only the running variant accepts actor
// progress; the scheduler owns queued/running/cancel/terminal lifecycle events.
int js_event_data(sqlite3 *, const char *rid, const char *kind, const char *message, json_t *data);
int js_event_active(sqlite3 *, const char *rid, const char *kind, const char *message,
                    json_t *data);
