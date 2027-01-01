#ifndef TERM_BACKGROUND_EVENT_H
#define TERM_BACKGROUND_EVENT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum background_event_mode { BACKGROUND_EVENT_NONE, BACKGROUND_EVENT_NOTICE, BACKGROUND_EVENT_CONTINUE };
enum background_event_status { BACKGROUND_EVENT_COMPLETED, BACKGROUND_EVENT_FAILED, BACKGROUND_EVENT_CANCELLED, BACKGROUND_EVENT_INTERRUPTED };

// Reserve before launch. Failure must refuse launch before any worker starts.
// Backends own all lifecycle state and never reuse a (handle,generation) pair.
// An event reservation neither grants permission nor replaces joining/reaping.
bool background_event_begin(const char *handle, uint64_t generation, enum background_event_mode mode);
// Publish only after the backend's terminal transition. The public receipt is
// borrowed; missing/oversized receipts still produce a terminal notification.
void background_event_finish(const char *handle, uint64_t generation, enum background_event_status status,
                     const char *receipt);
// A stopped solo slot cannot be reused while its delivery is outstanding.
bool background_event_outstanding(const char *handle, uint64_t generation);
// Use for failed launch, collected manual wait, accepted cancel, or teardown.
// Suppression also wins against later finish.
void background_event_suppress(const char *handle, uint64_t generation);

// Idle editor only. One issued notification is consumed once copied. Reset
// only after both backends have stopped their workers and disarmed producers.
uint64_t term_background_event(const uint8_t *op, size_t op_len, uint8_t *out, size_t cap);

#endif
