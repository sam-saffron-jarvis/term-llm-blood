#include "internal/app/proxy/requesthistory/record.h"
#include <string.h>

json_t *pr_decode(const char *data, size_t len, int sse) {
    if (!data || !len || len > 512u * 1024u)
        return NULL;
    if (sse)
        return pr_sse(data, len);

    /* Parse exactly one JSON response, never a prefix or text fallback. */
    if (memchr(data, '\0', len))
        return NULL;
    json_t *body = json_loadb(data, len, JSON_REJECT_DUPLICATES, NULL);
    if (!json_is_object(body)) {
        json_decref(body);
        return NULL;
    }

    json_t *usage = pr_usage(body);
    json_decref(body);
    return usage;
}
