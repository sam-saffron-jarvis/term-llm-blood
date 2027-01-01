#include "internal/app/proxy/requesthistory/record.h"

static int copy_fields(json_t *out, json_t *in, const char *const *keys, int integers) {
    for (; *keys; ++keys) {
        json_t *value = json_object_get(in, *keys);
        if ((integers ? json_is_integer(value) : json_is_string(value)) &&
            json_object_set(out, *keys, value) < 0)
            return -1;
    }
    return 0;
}

static int copy_usage(json_t *out, json_t *data) {
    /* Go Record.Usage wraps Usage in ObservedUsage. Preserve that layout,
     * but leave out protocol, identities, and pricing or billing evidence. */
    static const char *const counts[] = {"input",  "cached_input",   "cache_write",
                                         "output", "reasoning",      "total",
                                         "turns",  "cache_write_1h", NULL};
    json_t *source = json_object_get(json_object_get(data, "usage"), "usage");
    if (!json_is_object(source))
        return 0;

    json_t *usage = json_object();
    if (!usage)
        return -1;
    if (copy_fields(usage, source, counts, 1) < 0) {
        json_decref(usage);
        return -1;
    }
    if (!json_object_size(usage)) {
        json_decref(usage);
        return 0;
    }

    json_t *observed = json_object();
    if (!observed) {
        json_decref(usage);
        return -1;
    }
    if (json_object_set_new(observed, "usage", usage) < 0) {
        json_decref(observed);
        return -1;
    }
    return json_object_set_new(out, "usage", observed);
}

json_t *pr_view(json_t *data, long long seq) {
    static const char *const strings[] = {"id",          "caller_id", "caller_name",  "route",
                                          "method",      "path",      "local_prefix", "outcome",
                                          "provider_id", NULL};
    static const char *const integers[] = {"started",       "ended",    "status",
                                           "revision",      "sent",     "received",
                                           "first_byte_ms", "total_ms", NULL};
    if (!json_is_object(data))
        return NULL;

    json_t *view = json_object();
    if (!view)
        return NULL;
    if (json_object_set_new(view, "seq", json_integer(seq)) < 0 ||
        copy_fields(view, data, strings, 0) < 0 || copy_fields(view, data, integers, 1) < 0 ||
        copy_usage(view, data) < 0) {
        json_decref(view);
        return NULL;
    }
    return view;
}
