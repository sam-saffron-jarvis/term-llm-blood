#include "internal/llm/providers/responses/responses.h"

#include <string.h>

static bool valid_tool_name(json_t *name) {
    if (!json_is_string(name)) return false;
    size_t len = json_string_length(name);
    if (len == 0 || len > 64) return false;
    const unsigned char *s = (const unsigned char *)json_string_value(name);
    for (size_t i = 0; i < len; i++) {
        unsigned char c = s[i];
        if (!(c >= 'A' && c <= 'Z') && !(c >= 'a' && c <= 'z') &&
            !(c >= '0' && c <= '9') && c != '_' && c != '-') return false;
    }
    return true;
}

json_t *gpt_tools(json_t *tools, const char **err) {
    if (tools && !json_is_array(tools)) {
        if (err) *err = "invalid ChatGPT tools array";
        return NULL;
    }

    json_t *out = json_array();
    json_t *names = json_object();
    json_t *flat = NULL;
    const char *failure = "ChatGPT tool allocation failed";
    if (!out || !names) goto fail;

    size_t index;
    json_t *tool;
    json_array_foreach(tools, index, tool) {
        json_t *type = json_object_get(tool, "type");
        if (!json_is_string(type) || json_string_length(type) != sizeof("function") - 1 ||
            strcmp(json_string_value(type), "function") != 0) {
            failure = "unsupported ChatGPT tool type";
            goto fail;
        }
        json_t *function = json_object_get(tool, "function");
        json_t *name = json_object_get(function, "name");
        json_t *description = json_object_get(function, "description");
        json_t *parameters = json_object_get(function, "parameters");
        json_t *strict = json_object_get(function, "strict");
        if (!valid_tool_name(name) || (description && !json_is_string(description)) ||
            (strict && !json_is_boolean(strict))) {
            failure = "invalid ChatGPT function definition";
            goto fail;
        }
        // Validate the schema envelope; leave JSON Schema keywords and values intact.
        if (!json_is_object(parameters)) {
            failure = "invalid ChatGPT function parameters schema";
            goto fail;
        }
        const char *key = json_string_value(name);
        if (json_object_get(names, key)) {
            failure = "duplicate ChatGPT function name";
            goto fail;
        }

        flat = json_object();
        if (!flat || json_object_set_new(names, key, json_true()) != 0 ||
            json_object_set(flat, "type", type) != 0 ||
            json_object_set(flat, "name", name) != 0 ||
            json_object_set(flat, "parameters", parameters) != 0 ||
            (description && json_object_set(flat, "description", description) != 0) ||
            (strict && json_object_set(flat, "strict", strict) != 0) ||
            json_array_append(out, flat) != 0) goto fail;
        json_decref(flat);
        flat = NULL;
    }
    json_decref(names);
    return out;

fail:
    if (err) *err = failure;
    json_decref(flat);
    json_decref(names);
    json_decref(out);
    return NULL;
}
