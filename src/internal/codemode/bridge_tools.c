#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/codemode/bridge_tools.h"
#include "internal/codemode/code.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

uint64_t term_code_bridge_tool_scope(uint64_t op, uint64_t deadline_ms) {
    switch (op) {
    case 0:
        cm_bridge_shell_allow(false);
        cm_local_end();
        return 0;
    case 3:
        return cm_bridge_shell_pending() ? 1 : 0;
    case 1: case 4:
        if (!deadline_ms || cm_local_deadline_ms()) return 2;
        cm_bridge_shell_allow(op == 4);
        cm_local_begin(deadline_ms);
        return 0;
    case 2: {
        struct timespec now;
        const uint64_t deadline = cm_local_deadline_ms();
        if (!deadline || clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 2;
        const uint64_t ms = (uint64_t)now.tv_sec * 1000 + (uint64_t)now.tv_nsec / 1000000;
        if (ms >= deadline) return 1;
        return cm_local_stop() ? 2 : 0;
    }
    default:
        return 2;
    }
}

uint64_t term_code_bridge_tool_reply(const uint8_t *text, size_t text_len, uint64_t is_error,
                             uint64_t timed_out, uint8_t *out, size_t cap) {
    // Copy at most a bounded prefix. Three lookahead bytes let the shared
    // reply builder distinguish truncation from malformed UTF-8 at its limit.
    size_t take = text_len > CM_MAX_REPLY_TEXT + 4 ? CM_MAX_REPLY_TEXT + 4 : text_len;
    if (!out || (!text && take) || is_error > 1 || timed_out > 1 ||
        (take && memchr(text, 0, take))) return 0;
    char *part = strndup(take ? (const char *)text : "", take);
    if (!part) return 0;
    char *wire = cm_tool_reply(part, is_error != 0, timed_out != 0);
    free(part);
    if (!wire) return 0;
    uint64_t n = strlen(wire);
    if (n <= cap) memcpy(out, wire, n);
    else n = 0;
    free(wire);
    return n;
}
