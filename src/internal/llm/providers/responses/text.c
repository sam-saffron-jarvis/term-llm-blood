#include "internal/llm/providers/responses/responses.h"

#include <string.h>

int gpt_text(Gpt *s, json_t *event) {
    const char *type = json_string_value(json_object_get(event, "type"));
    if (!type) return 0;

    const char *key;
    size_t *bytes = &s->text_bytes;
    if (strcmp(type, "response.output_text.delta") == 0) {
        key = "content";
    } else if (strcmp(type, "response.refusal.delta") == 0) {
        key = "refusal";
    } else if (strcmp(type, "response.reasoning_summary_text.delta") == 0 ||
               strcmp(type, "response.reasoning_text.delta") == 0) {
        key = "reasoning_content";
        bytes = &s->reasoning_bytes;
    } else {
        // Ignore terminal snapshots: they repeat text already streamed.
        return 0;
    }

    json_t *value = json_object_get(event, "delta");
    if (!json_is_string(value)) {
        s->error = "Invalid ChatGPT text delta";
        return -1;
    }
    size_t len = json_string_length(value);
    if (!len) return 0;
    if (len > GPT_LIMIT || *bytes > GPT_LIMIT - len) {
        s->error = "ChatGPT streamed text exceeds size limit";
        return -1;
    }

    json_t *delta = json_pack("{s:O}", key, value);
    if (!delta || (strcmp(type, "response.reasoning_summary_text.delta") == 0 &&
                    json_object_set_new(delta, "reasoning_kind", json_string("summary")))) {
        json_decref(delta);
        s->error = "Could not allocate ChatGPT text delta";
        return -1;
    }
    int result = gpt_emit(s, delta, NULL, NULL);
    json_decref(delta);
    if (result == 0) *bytes += len;
    return result;
}
