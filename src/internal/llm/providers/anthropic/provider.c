#include "internal/llm/factory/provider.h"
#include <stdint.h>

// Blood @export entrypoint (src/internal/llm/providers/anthropic/request.blood).
// Return codes: 1=ok, -1=invalid, -2=short buffer (out_len=required), 0=trap.
extern int32_t term_anthropic_request(const uint8_t *body, size_t body_len,
                                      uint8_t *out, size_t cap, uint64_t *out_len);

// Thin C prototype wrapper for factory/host.c and proxyclient/body.c.
// `entry` holds provider credentials (api_key, headers) and is never read or
// serialized across the FFI boundary.
json_t *provider_anthropic_request(json_t *body, json_t *entry) {
    (void)entry;
    if (!json_is_object(body)) return NULL;
    char *encoded = json_dumps(body, JSON_COMPACT);
    if (!encoded) return NULL;
    size_t in_len = strlen(encoded);
    size_t cap = in_len + 65536u;
    uint8_t *buf = malloc(cap);
    if (!buf) { free(encoded); return NULL; }
    uint64_t out_len = 0;
    int32_t rc = term_anthropic_request((const uint8_t *)encoded, in_len, buf, cap, &out_len);
    if (rc == -2 && out_len > cap && out_len <= 64u * 1024u * 1024u) {
        uint8_t *bigger = realloc(buf, (size_t)out_len);
        if (bigger) {
            buf = bigger;
            cap = (size_t)out_len;
            out_len = 0;
            rc = term_anthropic_request((const uint8_t *)encoded, in_len, buf, cap, &out_len);
        }
    }
    free(encoded);
    json_t *out = (rc == 1 && out_len <= cap)
        ? json_loadb((const char *)buf, (size_t)out_len, JSON_REJECT_DUPLICATES, NULL)
        : NULL;
    free(buf);
    return out;
}
