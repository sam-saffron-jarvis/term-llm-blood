#ifndef TERM_B3_EVENT_H
#define TERM_B3_EVENT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum b3_event_mode { B3_EVENT_NONE, B3_EVENT_NOTICE, B3_EVENT_CONTINUE };
enum b3_event_status { B3_EVENT_COMPLETED, B3_EVENT_FAILED, B3_EVENT_CANCELLED, B3_EVENT_INTERRUPTED };

// Reserve before launch. Failure must refuse launch before any worker starts.
// Backends own all lifecycle state and never reuse a (handle,generation) pair.
// An event reservation neither grants permission nor replaces joining/reaping.
bool b3_event_begin(const char *handle, uint64_t generation, enum b3_event_mode mode);
// Publish only after the backend's terminal transition. The public receipt is
// borrowed; missing/oversized receipts still produce a terminal notification.
void b3_event_finish(const char *handle, uint64_t generation, enum b3_event_status status,
                     const char *receipt);
// A stopped solo slot cannot be reused while its delivery is outstanding.
bool b3_event_outstanding(const char *handle, uint64_t generation);
// Use for failed launch, collected manual wait, accepted cancel, or teardown.
// Suppression also wins against later finish.
void b3_event_suppress(const char *handle, uint64_t generation);

// Idle editor only. One issued notification is consumed once copied. Reset
// only after both backends have stopped their workers and disarmed producers.
uint64_t term_b3_event(const uint8_t *op, size_t op_len, uint8_t *out, size_t cap);

#endif
