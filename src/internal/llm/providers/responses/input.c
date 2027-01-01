#include "internal/llm/providers/responses/responses.h"
#include <string.h>

static bool string_is(json_t *value, const char *expected) {
    return json_is_string(value) && json_string_length(value) == strlen(expected) &&
           !memcmp(json_string_value(value), expected, strlen(expected));
}

static bool nonempty_string(json_t *value) {
    return json_is_string(value) && json_string_length(value) > 0;
}

json_t *gpt_input(json_t *messages, const char **err) {
    const char *error = "Invalid ChatGPT message history";
    json_t *input = json_array();
    json_t *pending = json_object();
    json_t *result = NULL;
    size_t i;
    json_t *message;
    if (!input || !pending || !json_is_array(messages)) goto done;

    json_array_foreach(messages, i, message) {
        json_t *role = json_object_get(message, "role");
        json_t *content = json_object_get(message, "content");
        if (string_is(role, "tool")) {
            json_t *id = json_object_get(message, "tool_call_id");
            if (!nonempty_string(id) || !json_is_string(content)) goto done;
            if (json_object_deln(pending, json_string_value(id), json_string_length(id))) goto done;
            if (json_array_append_new(input, json_pack("{s:s,s:O,s:O}",
                    "type", "function_call_output", "call_id", id, "output", content))) goto done;
            continue;
        }

        // The Chat Completions history builder emits each set of tool results
        // immediately after its assistant turn. Never send an unpaired set.
        if (json_object_size(pending)) goto done;
        bool assistant = string_is(role, "assistant");
        const char *wire_role;
        if (assistant) wire_role = "assistant";
        else if (string_is(role, "user")) wire_role = "user";
        else if (string_is(role, "system") || string_is(role, "developer")) wire_role = "developer";
        else goto done;

        // Only the local attachment adapter emits user content arrays.
        if (string_is(role, "user") && json_is_array(content)) {
            size_t j; json_t *part;
            json_t *parts = json_array();
            if (!parts) goto done;
            json_array_foreach(content,j,part) {
                json_t *url = json_object_get(json_object_get(part,"image_url"),"url");
                if (!string_is(json_object_get(part,"type"),"image_url") ||
                    !json_is_string(url) || strncmp(json_string_value(url),"data:image/",11) ||
                    json_array_append_new(parts,json_pack("{s:s,s:O}","type","input_image","image_url",url))) {
                    json_decref(parts); goto done;
                }
            }
            if (json_array_append_new(input,json_pack("{s:s,s:s,s:o}","type","message","role","user","content",parts)))goto done;
            continue;
        }
        // Only visible text is projected, even when reasoning_content exists.
        if (!json_is_string(content) && !(assistant && (!content || json_is_null(content)))) goto done;
        if (nonempty_string(content) && json_array_append_new(input, json_pack("{s:s,s:s,s:O}",
                "type", "message", "role", wire_role, "content", content))) goto done;
        if (!assistant) continue;

        json_t *calls = json_object_get(message, "tool_calls");
        if (!calls || json_is_null(calls)) continue;
        if (!json_is_array(calls)) goto done;
        size_t j;
        json_t *call;
        json_array_foreach(calls, j, call) {
            json_t *id = json_object_get(call, "id");
            json_t *function = json_object_get(call, "function");
            json_t *name = json_object_get(function, "name");
            json_t *args = json_object_get(function, "arguments");
            if (!string_is(json_object_get(call, "type"), "function") || !nonempty_string(id) ||
                !nonempty_string(name) || !json_is_string(args)) goto done;
            const char *key = json_string_value(id);
            size_t key_len = json_string_length(id);
            if (json_object_getn(pending, key, key_len) || json_object_setn_new(pending, key, key_len, json_true())) goto done;
            if (json_array_append_new(input, json_pack("{s:s,s:O,s:O,s:O}",
                    "type", "function_call", "call_id", id, "name", name, "arguments", args))) goto done;
        }
    }
    if (json_object_size(pending)) goto done;
    // Keep system updates in their original position as developer items,
    // matching the Go ChatGPT provider instead of repeating them at top level.
    result = json_pack("{s:s,s:O}", "instructions", "", "input", input);
done:
    json_decref(pending);
    json_decref(input);
    if (!result && err) *err = error;
    return result;
}
