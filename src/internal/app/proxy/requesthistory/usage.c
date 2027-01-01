#include "internal/app/proxy/requesthistory/record.h"
#include <string.h>

static int usage_count(json_t *result, const char *key, json_t *value) {
    if (!json_is_integer(value) || json_integer_value(value) < 0)
        return 0;
    return json_object_set(result, key, value);
}

json_t *pr_usage(json_t *body) {
    if (!json_is_object(body))
        return NULL;

    const char *type = js_text(body, "type");
    int responses = !strcmp(type, "response.completed") || !strcmp(type, "response.incomplete") ||
                    !strcmp(type, "response.failed") || !strcmp(type, "response.done");
    if (responses)
        body = json_object_get(body, "response");
    else if (!strncmp(type, "response.", sizeof("response.") - 1))
        return NULL;

    json_t *usage = json_object_get(body, "usage");
    if (!json_is_object(usage))
        return NULL;

    /* A declared object takes precedence; bare usage envelopes can use either schema. */
    const char *object = js_text(body, "object");
    if (!responses && strcmp(object, "chat.completion") &&
        strcmp(object, "chat.completion.chunk") && strcmp(object, "text_completion")) {
        responses = !strcmp(object, "response") || json_object_get(usage, "input_tokens") ||
                    json_object_get(usage, "output_tokens") ||
                    json_object_get(usage, "input_tokens_details") ||
                    json_object_get(usage, "output_tokens_details");
    }

    json_t *in_details =
        json_object_get(usage, responses ? "input_tokens_details" : "prompt_tokens_details");
    json_t *out_details =
        json_object_get(usage, responses ? "output_tokens_details" : "completion_tokens_details");
    json_t *reasoning = json_object_get(out_details, "reasoning_tokens");
    if (!responses && !reasoning)
        reasoning = json_object_get(usage, "reasoning_tokens");

    json_t *result = json_object();
    if (!result)
        return NULL;
    if (usage_count(result, "input",
                    json_object_get(usage, responses ? "input_tokens" : "prompt_tokens")) ||
        usage_count(result, "output",
                    json_object_get(usage, responses ? "output_tokens" : "completion_tokens")) ||
        usage_count(result, "cached_input", json_object_get(in_details, "cached_tokens")) ||
        usage_count(result, "reasoning", reasoning) ||
        usage_count(result, "total", json_object_get(usage, "total_tokens")) ||
        json_object_size(result) == 0) {
        json_decref(result);
        return NULL;
    }
    return result;
}
