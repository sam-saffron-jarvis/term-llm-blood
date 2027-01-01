#include "internal/llm/providers/responses/responses.h"
#include <string.h>

// Pure projection of the very same model and reasoning object used by
// gpt_request(). The consent UI must not interpret a suffix on its own.
uint64_t term_background_route(const uint8_t *selector, size_t len, uint8_t *out, size_t cap) {
    char pin[257];
    if (!len || len >= sizeof pin || memchr(selector, '\0', len)) return 0;
    memcpy(pin, selector, len);
    pin[len] = '\0';
    json_t *wire = gpt_model(pin, NULL);
    if (!wire) return 0;
    size_t n = json_dumpb(wire, (char *)out, cap, JSON_COMPACT);
    json_decref(wire);
    return n <= cap ? n : 0;
}
