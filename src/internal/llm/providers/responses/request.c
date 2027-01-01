#include "internal/llm/providers/responses/responses.h"
#include <string.h>

static bool string_is(const json_t *value, const char *text) {
    const char *s = json_string_value(value);
    size_t n = strlen(text);
    return s && json_string_length(value) == n && memcmp(s, text, n) == 0;
}

// Convert Chat Completions' nested named function choice to Responses' flat one.
static int set_tool_choice(json_t *request, json_t *choice, const char **err) {
    if (!choice) return 0;
    if (string_is(choice, "auto") || string_is(choice, "none") || string_is(choice, "required"))
        return json_object_set(request, "tool_choice", choice);
    json_t *name = json_object_get(json_object_get(choice, "function"), "name");
    const char *text = json_string_value(name);
    if (!string_is(json_object_get(choice, "type"), "function") ||
        !text || !*text || json_string_length(name) != strlen(text)) {
        *err = "Invalid ChatGPT tool choice";
        return -1;
    }
    return json_object_set_new(request, "tool_choice", json_pack("{s:s,s:O}",
        "type", "function", "name", name));
}

// As in Go, every ChatGPT turn asks for reasoning summaries. The effort is left
// out when neither the request nor the model selects one.
static int set_reasoning(json_t *request, json_t *model, json_t *explicit_effort, const char **err) {
    json_t *effort = json_object_get(json_object_get(model, "reasoning"), "effort");
    if (explicit_effort && !string_is(explicit_effort, "")) {
        static const char *const efforts[] = {"none", "minimal", "low", "medium", "high", "xhigh", "max"};
        size_t i = 0;
        while (i < sizeof efforts / sizeof *efforts && !string_is(explicit_effort, efforts[i])) ++i;
        if (i == sizeof efforts / sizeof *efforts) {
            *err = "Invalid ChatGPT reasoning effort";
            return -1;
        }
        effort = explicit_effort;
    }
    return json_object_set_new(request, "reasoning", effort
        ? json_pack("{s:O,s:s}", "effort", effort, "summary", "auto")
        : json_pack("{s:s}", "summary", "auto"));
}

static int set_speed(json_t *request, json_t *body) {
    json_t *tier = json_object_get(body, "service_tier");
    if (!tier || string_is(tier, "")) return 0;
    if (string_is(tier, "priority") || string_is(tier, "ultrafast"))
        return json_object_set(request, "service_tier", tier);
    return -1;
}

json_t *gpt_request(json_t *body, const char **err) {
    const char *local_err;
    if (!err) err = &local_err;
    *err = NULL;
    json_t *model = NULL, *input = NULL, *tools = NULL, *request = NULL;
    json_t *model_value = json_object_get(body, "model");
    const char *name = json_string_value(model_value);
    json_t *messages = json_object_get(body, "messages");
    if (!name || !*name || json_string_length(model_value) != strlen(name) || !json_is_array(messages)) {
        *err = "Invalid ChatGPT request";
        goto done;
    }
    model = gpt_model(name, err);
    if (!model) goto done;
    input = gpt_input(messages, err);
    if (!input) goto done;
    json_t *definitions = json_object_get(body, "tools");
    bool search = json_is_true(json_object_get(body, "term_native_search"));
    if (definitions || search) {
        tools = gpt_tools(definitions, err);
        if (!tools || (search && json_array_insert_new(tools, 0, json_pack("{s:s}", "type", "web_search")))) goto done;
    }

    // Build an allowlisted envelope, not a copy of the Chat Completions body.
    // The ChatGPT backend does not use sampling, token caps, or cache controls here.
    // System text travels as developer input items: top-level instructions are
    // billed uncached, so Go never sends them to this backend.
    request = json_pack("{s:O,s:O,s:[s],s:b,s:b}",
        "model", json_object_get(model, "model"),
        "input", json_object_get(input, "input"),
        "include", "reasoning.encrypted_content",
        "stream", 1, "store", 0);
    if (!request ||
        (json_array_size(tools) && json_object_set(request, "tools", tools)) ||
        set_tool_choice(request, json_object_get(body, "tool_choice"), err) ||
        set_reasoning(request, model, json_object_get(body, "reasoning_effort"), err) ||
        set_speed(request, body) ||
        (json_is_true(json_object_get(body, "parallel_tool_calls")) &&
            json_object_set_new(request, "parallel_tool_calls", json_true()))) {
        json_decref(request);
        request = NULL;
    }

done:
    json_decref(tools);
    json_decref(input);
    json_decref(model);
    if (!request && !*err) *err = "Cannot build ChatGPT request";
    return request;
}
