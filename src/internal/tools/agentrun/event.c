#define _POSIX_C_SOURCE 200809L
#include "internal/tools/agentrun/event.h"
#include "internal/swarm/native.h"

#include <inttypes.h>
#include <jansson.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Eight 8 KiB results need up to 6 bytes per byte in receipt JSON and
// 7 in the event's nested JSON string. Reserve another 64 KiB for bounded
// member metadata and framing. Keep in sync with BACKGROUND_RESULT_PACKET_CAP.
enum { EVENT_LIMIT = 64, HANDLE_CAP = 32, WIRE_CAP = 512 * 1024 };

static const char *const terminal_names[] = {
    [BACKGROUND_EVENT_COMPLETED] = "completed", [BACKGROUND_EVENT_FAILED] = "failed",
    [BACKGROUND_EVENT_CANCELLED] = "cancelled", [BACKGROUND_EVENT_INTERRUPTED] = "interrupted",
};

struct event {
    char handle[HANDLE_CAP];
    uint64_t generation, order;
    enum background_event_mode mode;
    enum background_event_status status;
    char *receipt; // Already escaped as one JSON string; NULL means unavailable.
};

// A solo monitor thread can publish concurrently with team dispatch or an
// idle editor claim. No locked path calls back into either runtime.
static pthread_mutex_t event_lock = PTHREAD_MUTEX_INITIALIZER;
static struct event events[EVENT_LIMIT];
static uint64_t order;

static bool valid_key(const char *handle, uint64_t generation) {
    if (!handle || !generation || strnlen(handle, HANDLE_CAP) >= HANDLE_CAP) return false;
    const char *digits;
    if (!strncmp(handle, "agent-", 6)) digits = handle + 6;
    else if (!strncmp(handle, "team-", 5)) digits = handle + 5;
    else return false;
    if (*digits < '1' || *digits > '9') return false;
    do { ++digits; } while (*digits >= '0' && *digits <= '9');
    return !*digits;
}

static struct event *find(const char *handle, uint64_t generation) {
    for (size_t i = 0; i < EVENT_LIMIT; ++i)
        if (events[i].generation == generation && !strcmp(events[i].handle, handle)) return &events[i];
    return NULL;
}

static void clear(struct event *event) {
    free(event->receipt);
    *event = (struct event){0};
}

bool background_event_begin(const char *handle, uint64_t generation, enum background_event_mode mode) {
    if (!valid_key(handle, generation)) return false;
    if (mode == BACKGROUND_EVENT_NONE) return true;
    if (mode != BACKGROUND_EVENT_NOTICE && mode != BACKGROUND_EVENT_CONTINUE) return false;
    bool reserved = false;
    pthread_mutex_lock(&event_lock);
    if (!find(handle, generation)) {
        for (size_t i = 0; i < EVENT_LIMIT; ++i) {
            struct event *event = &events[i];
            if (event->generation) continue;
            memcpy(event->handle, handle, strlen(handle) + 1);
            event->generation = generation;
            event->mode = mode;
            reserved = true;
            break;
        }
    }
    pthread_mutex_unlock(&event_lock);
    return reserved;
}

static char *escape_receipt(const char *receipt) {
    if (!receipt) return NULL;
    size_t len = strnlen(receipt, WIRE_CAP);
    if (!len || len >= WIRE_CAP) return NULL;
    json_t *value = json_stringn(receipt, len);
    char *escaped = value ? json_dumps(value, JSON_ENCODE_ANY | JSON_COMPACT) : NULL;
    json_decref(value);
    if (escaped && strlen(escaped) > WIRE_CAP - 256) {
        free(escaped);
        return NULL;
    }
    return escaped;
}

void background_event_finish(const char *handle, uint64_t generation, enum background_event_status status,
                     const char *receipt) {
    if (!valid_key(handle, generation) || (unsigned)status >= sizeof terminal_names / sizeof *terminal_names)
        return;
    pthread_mutex_lock(&event_lock);
    struct event *event = find(handle, generation);
    if (event && !event->order) {
        event->receipt = escape_receipt(receipt);
        event->status = status;
        event->order = ++order;
    }
    pthread_mutex_unlock(&event_lock);
}

bool background_event_outstanding(const char *handle, uint64_t generation) {
    pthread_mutex_lock(&event_lock);
    bool reserved = find(handle, generation) != NULL;
    pthread_mutex_unlock(&event_lock);
    return reserved;
}

void background_event_suppress(const char *handle, uint64_t generation) {
    if (!valid_key(handle, generation)) return;
    pthread_mutex_lock(&event_lock);
    struct event *event = find(handle, generation);
    if (event) clear(event);
    pthread_mutex_unlock(&event_lock);
}

static size_t next_event(uint8_t *out, size_t cap) {
    struct event *ready = NULL;
    for (size_t i = 0; i < EVENT_LIMIT; ++i) {
        struct event *event = &events[i];
        if (event->order && (!ready || event->order < ready->order)) ready = event;
    }
    if (!ready) return sw_packet(true, NULL, 0, out, cap);
    char head[192];
    int n = snprintf(head, sizeof head,
                     "{\"handle\":\"%s\",\"generation\":%" PRIu64 ",\"mode\":\"%s\",\"status\":\"%s\",\"receipt\":",
                     ready->handle, ready->generation,
                     ready->mode == BACKGROUND_EVENT_CONTINUE ? "continue" : "notice",
                     terminal_names[ready->status]);
    const char *receipt = ready->receipt ? ready->receipt : "\"\"";
    size_t bytes = strlen(receipt);
    if (n < 0 || (size_t)n >= sizeof head || (size_t)n + bytes + 2 > cap)
        return sw_error("completion packet exceeds buffer", out, cap);
    out[0] = '+';
    size_t at = (size_t)n + 1;
    memcpy(out + 1, head, (size_t)n);
    memcpy(out + at, receipt, bytes);
    out[at + bytes] = '}';
    clear(ready);
    return at + bytes + 1;
}

static bool is_op(const uint8_t *op, size_t len, const char *name) {
    return strlen(name) == len && !memcmp(op, name, len);
}

uint64_t term_background_event(const uint8_t *op, size_t op_len, uint8_t *out, size_t cap) {
    if (!op || !out || !cap) return 0;
    size_t result;
    pthread_mutex_lock(&event_lock);
    if (is_op(op, op_len, "next")) {
        result = next_event(out, cap);
    } else if (is_op(op, op_len, "pending")) {
        bool pending = false;
        for (size_t i = 0; i < EVENT_LIMIT; ++i) pending |= events[i].generation != 0;
        result = pending ? sw_packet(true, "yes", 3, out, cap) : sw_packet(true, "no", 2, out, cap);
    } else if (is_op(op, op_len, "reset")) {
        for (size_t i = 0; i < EVENT_LIMIT; ++i) clear(&events[i]);
        order = 0;
        result = sw_packet(true, NULL, 0, out, cap);
    } else {
        result = sw_error("invalid completion operation", out, cap);
    }
    pthread_mutex_unlock(&event_lock);
    return result;
}
