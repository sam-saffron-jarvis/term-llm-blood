#include "internal/llm/providers/responses/responses.h"

#include <string.h>

static bool has_type(json_t *item, const char *type) {
    json_t *value = json_object_get(item, "type");
    size_t len = strlen(type);
    return json_is_string(value) && json_string_length(value) == len &&
           memcmp(json_string_value(value), type, len) == 0;
}

static bool refusal_message(json_t *item) {
    if (!has_type(item, "message")) return false;
    size_t i;
    json_t *part;
    json_array_foreach(json_object_get(item, "content"), i, part) {
        if (has_type(part, "refusal")) return true;
    }
    return false;
}

// Worker policy must see the refusal even when text has already streamed,
// when a message snapshot is the only signal, or when calls accompany it.
bool gpt_refusal_event(json_t *event) {
    if (has_type(event, "response.refusal.delta") || has_type(event, "response.refusal.done")) return true;
    if (has_type(event, "response.content_part.added") || has_type(event, "response.content_part.done"))
        return has_type(json_object_get(event, "part"), "refusal");
    if (has_type(event, "response.output_item.added") || has_type(event, "response.output_item.done"))
        return refusal_message(json_object_get(event, "item"));
    if (has_type(event, "response.completed")) {
        size_t i;
        json_t *item;
        json_array_foreach(json_object_get(json_object_get(event, "response"), "output"), i, item) {
            if (refusal_message(item)) return true;
        }
    }
    return false;
}

int gpt_final_text(Gpt *s, json_t *response) {
    // Final output repeats streamed deltas; use it only as a fallback.
    if (s->text_bytes != 0) return 0;

    size_t i;
    json_t *item;
    json_array_foreach(json_object_get(response, "output"), i, item) {
        if (!has_type(item, "message")) continue;

        size_t j;
        json_t *part;
        json_array_foreach(json_object_get(item, "content"), j, part) {
            json_t *text;
            if (has_type(part, "output_text")) text = json_object_get(part, "text");
            else if (has_type(part, "refusal")) text = json_object_get(part, "refusal");
            else continue;

            size_t len = json_string_length(text);
            if (len == 0) continue;
            if (len > GPT_LIMIT - s->text_bytes) return -1;
            json_t *delta = json_pack("{s:O}", "content", text);
            if (!delta) return -1;
            int rc = gpt_emit(s, delta, NULL, NULL);
            json_decref(delta);
            if (rc != 0) return -1;
            s->text_bytes += len;
        }
    }
    return 0;
}
