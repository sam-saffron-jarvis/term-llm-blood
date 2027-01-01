#include "internal/app/proxy/relay.h"
#include <string.h>

static int usage_count(json_t *result, const char *key, json_t *value) {
    if (!json_is_integer(value) || json_integer_value(value) < 0)
        return 0;
    return json_object_set(result, key, value);
}

json_t *proxy_anthropic_usage(json_t *body) {
    if (!json_is_object(body))
        return NULL;

    json_t *type = json_object_get(body, "type");
    const char *name = json_string_value(type);
    if (!name || json_string_length(type) != strlen(name))
        return NULL;
    if (!strcmp(name, "message_start"))
        body = json_object_get(body, "message");
    else if (strcmp(name, "message") && strcmp(name, "message_delta"))
        return NULL;

    json_t *usage = json_object_get(body, "usage");
    if (!json_is_object(usage))
        return NULL;

    json_t *result = json_object();
    if (!result)
        return NULL;
    if (usage_count(result, "input", json_object_get(usage, "input_tokens")) ||
        usage_count(result, "output", json_object_get(usage, "output_tokens")) ||
        usage_count(result, "cached_input", json_object_get(usage, "cache_read_input_tokens")) ||
        usage_count(result, "cache_write", json_object_get(usage, "cache_creation_input_tokens")) ||
        json_object_size(result) == 0) {
        json_decref(result);
        return NULL;
    }
    return result;
}
