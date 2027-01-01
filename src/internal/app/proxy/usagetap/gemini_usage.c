#include "internal/app/proxy/relay.h"

json_t *proxy_gemini_usage(json_t *body) {
    static const struct {
        const char *field;
        const char *key;
        int zero_if_omitted;
    } counts[] = {
        {"promptTokenCount", "input", 0},       {"candidatesTokenCount", "output", 0},
        {"totalTokenCount", "total", 0},        {"cachedContentTokenCount", "cached_input", 1},
        {"thoughtsTokenCount", "reasoning", 1},
    };

    json_t *usage = json_object_get(body, "usageMetadata");
    if (!usage)
        usage = json_object_get(json_object_get(body, "response"), "usageMetadata");
    if (!json_is_object(usage))
        return NULL;

    json_t *result = json_object();
    if (!result)
        return NULL;
    json_t *prompt = json_object_get(usage, "promptTokenCount");
    int has_prompt = json_is_integer(prompt) && json_integer_value(prompt) >= 0;
    for (size_t i = 0; i < sizeof counts / sizeof counts[0]; i++) {
        json_t *value = json_object_get(usage, counts[i].field);
        int err = 0;
        if (json_is_integer(value) && json_integer_value(value) >= 0)
            err = json_object_set(result, counts[i].key, value);
        else if (!value && has_prompt && counts[i].zero_if_omitted)
            /* Proto3 JSON omits zero-valued cache and thinking counts. */
            err = json_object_set_new(result, counts[i].key, json_integer(0));
        if (err) {
            json_decref(result);
            return NULL;
        }
    }
    if (json_object_size(result) == 0) {
        json_decref(result);
        return NULL;
    }
    return result;
}
