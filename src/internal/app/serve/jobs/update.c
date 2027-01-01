#include "internal/app/serve/jobs/jobs.h"

static int js_writable_key(const char *key, size_t len) {
    static const char *const fields[] = {
        "name",
        "description",
        "enabled",
        "runner_type",
        "runner_config",
        "trigger_type",
        "trigger_config",
        "schedule_timezone",
        "timeout_seconds",
        "concurrency_policy",
        "max_concurrent_runs",
        "misfire_policy",
        "retry_policy",
        "labels",
    };
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
        if (strlen(fields[i]) == len && memcmp(fields[i], key, len) == 0)
            return 1;
    }
    return 0;
}

json_t *js_merge(json_t *prior, json_t *patch) {
    if ((prior && !json_is_object(prior)) || !json_is_object(patch))
        return NULL;

    json_t *out = prior ? json_deep_copy(prior)
                        : json_pack("{s:b,s:i,s:s,s:i,s:s,s:{}}", "enabled", 1, "timeout_seconds", 300,
                                    "concurrency_policy", "forbid", "max_concurrent_runs", 1,
                                    "misfire_policy", "skip", "trigger_config");
    if (!out)
        return NULL;

    for (void *it = json_object_iter(patch); it; it = json_object_iter_next(patch, it)) {
        const char *key = json_object_iter_key(it);
        if (!js_writable_key(key, json_object_iter_key_len(it)))
            goto fail;
        json_t *value = json_deep_copy(json_object_iter_value(it));
        if (!value || json_object_set_new(out, key, value) != 0)
            goto fail;
    }
    return out;

fail:
    json_decref(out);
    return NULL;
}
