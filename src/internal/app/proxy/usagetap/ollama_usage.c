#include "internal/app/proxy/relay.h"

static int usage_count(json_t *result, const char *key, json_t *value) {
    if (!json_is_integer(value) || json_integer_value(value) < 0)
        return 0;
    return json_object_set(result, key, value);
}

json_t *proxy_ollama_usage(json_t *body) {
    if (!json_is_object(body) || !json_is_true(json_object_get(body, "done")))
        return NULL;

    json_t *result = json_object();
    if (!result)
        return NULL;
    if (usage_count(result, "input", json_object_get(body, "prompt_eval_count")) ||
        usage_count(result, "output", json_object_get(body, "eval_count")) ||
        json_object_size(result) == 0) {
        json_decref(result);
        return NULL;
    }
    return result;
}
