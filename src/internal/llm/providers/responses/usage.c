#include "internal/llm/providers/responses/responses.h"

#include <limits.h>

static json_t *usage_count(json_t *obj, const char *key) {
    json_t *value = json_object_get(obj, key);
    return json_is_integer(value) && json_integer_value(value) >= 0 ? value : NULL;
}

static int usage_details(json_t *out, const char *key, json_t *first,
                         const char *first_key, json_t *second,
                         const char *second_key) {
    if (!first && !second) return 0;
    json_t *details = json_object();
    if (!details) return -1;
    if ((first && json_object_set(details, first_key, first) != 0) ||
        (second && json_object_set(details, second_key, second) != 0)) {
        json_decref(details);
        return -1;
    }
    return json_object_set_new(out, key, details);
}

json_t *gpt_usage(json_t *response) {
    json_t *usage = json_object_get(response, "usage");
    if (!usage || json_is_null(usage)) return json_null();
    if (!json_is_object(usage)) return NULL;

    // Responses input includes cached tokens; ChatCompletions prompt does too.
    json_t *input_count = json_object_get(usage, "input_tokens");
    json_t *output_count = json_object_get(usage, "output_tokens");
    if (json_is_null(input_count)) input_count = NULL;
    if (json_is_null(output_count)) output_count = NULL;
    if ((input_count && !usage_count(usage, "input_tokens")) ||
        (output_count && !usage_count(usage, "output_tokens"))) return NULL;
    json_int_t prompt = json_integer_value(input_count);
    json_int_t completion = json_integer_value(output_count);
    json_t *reported_total = usage_count(usage, "total_tokens");
#if JSON_INTEGER_IS_LONG_LONG
    const json_int_t max = LLONG_MAX;
#else
    const json_int_t max = LONG_MAX;
#endif
    if (!reported_total && prompt > max - completion) return NULL;
    json_int_t total = reported_total ? json_integer_value(reported_total)
                                     : prompt + completion;
    json_t *out = json_pack("{s:I}", "total_tokens", total);
    if (!out) return NULL;
    if ((input_count && json_object_set(out, "prompt_tokens", input_count)) ||
        (output_count && json_object_set(out, "completion_tokens", output_count))) {
        json_decref(out);
        return NULL;
    }

    json_t *input = json_object_get(usage, "input_tokens_details");
    json_t *output = json_object_get(usage, "output_tokens_details");
    if (usage_details(out, "prompt_tokens_details", usage_count(input, "cached_tokens"),
                      "cached_tokens", usage_count(input, "cache_write_tokens"),
                      "cache_write_tokens") != 0 ||
        usage_details(out, "completion_tokens_details", usage_count(output, "reasoning_tokens"),
                      "reasoning_tokens", NULL, NULL) != 0) {
        json_decref(out);
        return NULL;
    }
    return out;
}
