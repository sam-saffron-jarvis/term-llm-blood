#include "internal/llm/factory/provider.h"
#include <stdint.h>

/* Match the native Gemini config: one level or a signed 32-bit budget. */
static int valid_thinking(json_t *config) {
    if (!json_is_object(config) || json_object_size(config) != 1) return 0;
    json_t *budget = json_object_get(config, "thinkingBudget");
    if (budget) {
        if (!json_is_integer(budget)) return 0;
        json_int_t n = json_integer_value(budget);
        return n >= -1 && n <= INT32_MAX;
    }
    const char *level = json_string_value(json_object_get(config, "thinkingLevel"));
    return level && (!strcmp(level, "MINIMAL") || !strcmp(level, "LOW") ||
                     !strcmp(level, "MEDIUM") || !strcmp(level, "HIGH") ||
                     !strcmp(level, "XHIGH"));
}

/* Inputs are borrowed; the result is owned, as with provider_gemini_request. */
json_t *gemini_delegated_body(json_t *body, json_t *entry, const char *thinking) {
    if (!thinking || !*thinking) return provider_gemini_request(body, entry);
    json_t *config = json_loads(thinking, JSON_REJECT_DUPLICATES, NULL);
    json_t *out = valid_thinking(config) ? provider_gemini_request(body, entry) : NULL;
    if (out) {
        json_t *generation = json_object_get(out, "generationConfig");
        if (!generation) {
            generation = json_object();
            if (json_object_set_new(out, "generationConfig", generation)) generation = NULL;
        }
        if (!generation || json_object_set(generation, "thinkingConfig", config)) {
            json_decref(out);
            out = NULL;
        }
    }
    json_decref(config);
    return out;
}
