#pragma once
#include <stddef.h>
#include <stdint.h>

/* Parent only: scoped cooperative deadline, not an authorization grant. */
uint64_t term_code_bridge_tool_scope(uint64_t op, uint64_t deadline_ms);
uint64_t term_code_bridge_tool_reply(const uint8_t *text, size_t text_len, uint64_t is_error,
                             uint64_t timed_out, uint8_t *out, size_t cap);
