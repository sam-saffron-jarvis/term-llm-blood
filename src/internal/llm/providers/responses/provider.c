#include "internal/llm/factory/provider.h"

static const char *string_value(const json_t *value) {
    const char *s = json_string_value(value);
    return s && !memchr(s, '\0', json_string_length(value)) ? s : NULL;
}

static bool whitespace(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\f' || c == '\v';
}

static char lower_ascii(char c) {
    return c >= 'A' && c <= 'Z' ? (char)(c + ('a' - 'A')) : c;
}

static bool equal_fold(const char *left, const char *right, size_t n) {
    for (size_t i = 0; i < n; ++i)
        if (lower_ascii(left[i]) != lower_ascii(right[i])) return false;
    return true;
}

static bool is_string(const json_t *value, const char *expected) {
    const char *s = string_value(value);
    return s && !strcmp(s, expected);
}

// Bound traversal and reject embedded NULs in values and schema keys. The
// transport bounds the serialized request size before calling this builder.
static bool valid_json(const json_t *value, unsigned depth) {
    if (depth == 128) return false;
    if (json_is_string(value)) return string_value(value) != NULL;
    if (json_is_object(value)) {
        for (void *it = json_object_iter((json_t *)value); it; it = json_object_iter_next((json_t *)value, it)) {
            if (memchr(json_object_iter_key(it), '\0', json_object_iter_key_len(it)) ||
                !valid_json(json_object_iter_value(it), depth + 1)) return false;
        }
    } else if (json_is_array(value)) {
        size_t i;
        json_t *item;
        json_array_foreach(value, i, item)
            if (!valid_json(item, depth + 1)) return false;
    }
    return true;
}

static bool token(const char *s) {
    if (!s || !*s || strlen(s) > 64) return false;
    for (; *s; ++s) {
        char c = lower_ascii(*s);
        if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '_' && c != '-') return false;
    }
    return true;
}

static bool model_is(const char *s, size_t n, const char *id) {
    return n == strlen(id) && equal_fold(s, id, n);
}

static bool gpt56(const char *s, size_t n) {
    return model_is(s, n, "gpt-5.6-sol") || model_is(s, n, "gpt-5.6-terra") ||
           model_is(s, n, "gpt-5.6-luna");
}

static const char *model_leaf(const char *s) {
    const char *slash = strrchr(s, '/');
    return slash ? slash + 1 : s;
}

static bool gpt5(const char *s, size_t n) {
    return n >= 5 && equal_fold(s, "gpt-5", 5);
}

// This is the direct OpenAI table, not the ChatGPT/Codex account catalog.
static const char *split_effort(const char *model, json_t *entry, size_t *len) {
    json_t *models = json_object_get(entry, "models");
    size_t i;
    json_t *row;
    json_array_foreach(models, i, row) {
        const char *id = string_value(json_object_get(row, "id"));
        if (id && model_is(model, *len, id) && json_array_size(json_object_get(row, "reasoning_efforts")))
            return NULL;
    }
    json_array_foreach(models, i, row) {
        const char *id = string_value(json_object_get(row, "id"));
        if (!id) continue;
        size_t base = strlen(id), j;
        if (*len <= base || model[base] != '-' || !equal_fold(model, id, base)) continue;
        json_t *efforts = json_object_get(row, "reasoning_efforts"), *value;
        json_array_foreach(efforts, j, value) {
            const char *effort = string_value(value);
            if (token(effort) && !strcmp(model + base + 1, effort)) {
                *len = base;
                return effort;
            }
        }
    }

    const char *s = model_leaf(model);
    const char *suffix = strrchr(s, '-');
    if (!suffix || suffix == s) return NULL;
    size_t n = (size_t)(suffix - s);
    const char *effort = suffix + 1;
    bool common = !strcmp(effort, "low") || !strcmp(effort, "medium") ||
                  !strcmp(effort, "high") || !strcmp(effort, "xhigh");
    bool max = !strcmp(effort, "max"), none = !strcmp(effort, "none");
    if (gpt56(s, n) || model_is(s, n, "gpt-6-luna")) {
        if (!common && !max && !none) return NULL;
    } else if (model_is(s, n, "gpt-6.3-astra") || model_is(s, n, "gpt-6.1-sol")) {
        if (!common && !max) return NULL;
    } else if (!gpt5(s, n) || (n >= 10 && equal_fold(s + n - 10, "-codex-max", 10)) ||
               (!common && strcmp(effort, "minimal"))) {
        return NULL;
    }
    *len = (size_t)(suffix - model);
    return effort;
}

static int set_reasoning(json_t *request, json_t *body, const char *leaf, const char *effort) {
    json_t *value = json_object_get(body, "reasoning_effort");
    if (value && !is_string(value, "")) {
        effort = string_value(value);
        if (!token(effort)) return -1;
    }
    bool known = gpt5(leaf, strlen(leaf)) || !strncmp(leaf, "gpt-6", 5) ||
                 (leaf[0] == 'o' && leaf[1] >= '1' && leaf[1] <= '9' &&
                  (!leaf[2] || leaf[2] == '-'));
    if (!known && !effort) return 0;
    // Request summaries for reasoning-capable models, not arbitrary API IDs
    // (e.g. GPT-4.1 rejects reasoning parameters).
    json_t *mode = json_object_get(body, "reasoning_mode");
    if (mode && (!is_string(mode, "pro") || !gpt56(leaf, strlen(leaf)))) return -1;
    json_t *reasoning = mode ? json_pack("{s:O}", "mode", mode)
        : (effort ? json_pack("{s:s,s:s}", "summary", "auto", "effort", effort)
                  : json_pack("{s:s}", "summary", "auto"));
    if (!reasoning) return -1;
    if (mode && effort && json_object_set_new(reasoning, "effort", json_string(effort))) {
        json_decref(reasoning);
        return -1;
    }
    return json_object_set_new(request, "reasoning", reasoning);
}

static int set_service_tier(json_t *request, json_t *body, json_t *entry) {
    json_t *value = json_object_get(body, "service_tier");
    if (!value) value = json_object_get(entry, "service_tier");
    if (!value) return 0;
    const char *s = string_value(value);
    if (!s) return -1;
    while (whitespace(*s)) ++s;
    size_t n = strlen(s);
    while (n && whitespace(s[n - 1])) --n;
    if (!n) return 0;
    if (model_is(s, n, "fast") || model_is(s, n, "priority")) { s = "priority"; n = 8; }
    else if (model_is(s, n, "ultrafast")) { s = "ultrafast"; n = 9; }
    return n > 64 ? -1 : json_object_set_new(request, "service_tier", json_stringn(s, n));
}

static int set_format(json_t *request, json_t *response_format) {
    if (!response_format || json_is_null(response_format)) return 0;
    json_t *type = json_object_get(response_format, "type");
    json_t *format;
    if (is_string(type, "text") || is_string(type, "json_object")) {
        format = json_pack("{s:O}", "type", type);
    } else if (is_string(type, "json_schema")) {
        json_t *spec = json_object_get(response_format, "json_schema");
        json_t *name = json_object_get(spec, "name");
        json_t *schema = json_object_get(spec, "schema");
        json_t *desc = json_object_get(spec, "description");
        json_t *strict = json_object_get(spec, "strict");
        if (!token(string_value(name)) || !json_is_object(schema) ||
            (desc && !json_is_string(desc)) || (strict && !json_is_boolean(strict))) return -1;
        format = json_pack("{s:O,s:O,s:O}", "type", type, "name", name, "schema", schema);
        if (!format || (desc && json_object_set(format, "description", desc)) ||
            (strict && json_object_set(format, "strict", strict))) {
            json_decref(format);
            return -1;
        }
    } else return -1;
    if (!format) return -1;
    json_t *text = json_pack("{s:O}", "format", format);
    json_decref(format);
    return json_object_set_new(request, "text", text);
}

static int set_tool_choice(json_t *request, json_t *choice, json_t *tools) {
    if (!choice) return 0;
    if (is_string(choice, "auto") || is_string(choice, "none") || is_string(choice, "required"))
        return json_object_set(request, "tool_choice", choice);
    json_t *name = json_object_get(json_object_get(choice, "function"), "name");
    if (!is_string(json_object_get(choice, "type"), "function") || !token(string_value(name))) return -1;
    size_t i;
    json_t *tool;
    json_array_foreach(tools, i, tool) {
        if (is_string(json_object_get(tool, "name"), json_string_value(name)))
            return json_object_set_new(request, "tool_choice", json_pack("{s:s,s:O}",
                "type", "function", "name", name));
    }
    return -1;
}

static int set_generation(json_t *request, json_t *body) {
    const char *const sampling[] = {"temperature", "top_p"};
    for (size_t i = 0; i < sizeof sampling / sizeof *sampling; ++i) {
        json_t *value = json_object_get(body, sampling[i]);
        if (value && (!json_is_number(value) || json_object_set(request, sampling[i], value))) return -1;
    }
    json_t *cap = json_object_get(body, "max_output_tokens");
    if (!cap) cap = json_object_get(body, "max_completion_tokens");
    if (!cap) cap = json_object_get(body, "max_tokens");
    if (!cap) return 0;
    if (!json_is_integer(cap) || json_integer_value(cap) < 0) return -1;
    return json_integer_value(cap) > 0 ? json_object_set(request, "max_output_tokens", cap) : 0;
}

// A delegated named launch can check the same exact wire ID before any HTTP.
// Never consult the canonical OpenAI config for another profile's selector.
size_t openai_scoped_wire_len(const char *model, json_t *entry) {
    size_t len = strlen(model);
    split_effort(model, entry, &len);
    return len;
}

json_t *provider_responses_request(json_t *body, json_t *entry) {
    const char *model = string_value(json_object_get(body, "model"));
    if (!model || !*model || !provider_valid_model(model) || !valid_json(body, 0)) return NULL;
    size_t len = strlen(model);
    const char *effort = split_effort(model, entry, &len);
    if (!effort) {
        const char *configured = string_value(json_object_get(entry, "model"));
        if (configured && provider_valid_model(configured)) {
            size_t configured_len = strlen(configured);
            effort = split_effort(configured, entry, &configured_len);
        }
    }

    // Reuse the ChatGPT history/tool projections, not its model validation or
    // envelope. Do not forward response IDs, arbitrary include, or store flags.
    json_t *history = gpt_input(json_object_get(body, "messages"), NULL);
    json_t *items = json_object_get(history, "input");
    json_t *tools = gpt_tools(json_object_get(body, "tools"), NULL);
    json_t *request = NULL;
    if (!json_array_size(items) || !tools) goto done;
    request = json_pack("{s:s%,s:O,s:b,s:b}", "model", model, len, "input", items,
                        "stream", 1, "store", 0);
    if (!request) goto done;

    size_t i;
    json_t *item;
    json_array_foreach(items, i, item) {
        size_t j;
        json_t *part;
        json_array_foreach(json_object_get(item, "content"), j, part) {
            if (is_string(json_object_get(part, "type"), "input_image") &&
                json_object_set_new(part, "detail", json_string("auto"))) goto fail;
        }
    }
    json_array_foreach(tools, i, item) {
        // Responses can otherwise normalize omitted strictness into strict
        // schemas. Local tools may have optional parameters.
        if (!json_object_get(item, "strict") && json_object_set_new(item, "strict", json_false())) goto fail;
    }
    if (json_is_true(json_object_get(body, "term_native_search")) &&
        json_array_insert_new(tools, 0, json_pack("{s:s}", "type", "web_search_preview"))) goto fail;
    json_t *parallel = json_object_get(body, "parallel_tool_calls");
    if (parallel && !json_is_boolean(parallel)) goto fail;
    if (json_array_size(tools) && (json_object_set(request, "tools", tools) ||
        json_object_set(request, "parallel_tool_calls", parallel ? parallel : json_false()))) goto fail;

    json_t *wire_model = json_object_get(request, "model");
    if (set_tool_choice(request, json_object_get(body, "tool_choice"), tools) ||
        set_reasoning(request, body, model_leaf(json_string_value(wire_model)), effort) ||
        set_service_tier(request, body, entry) ||
        set_format(request, json_object_get(body, "response_format")) ||
        set_generation(request, body)) goto fail;
    if (!json_is_false(json_object_get(entry, "request_encrypted_reasoning")) &&
        json_object_set_new(request, "include", json_pack("[s]", "reasoning.encrypted_content"))) goto fail;
    goto done;
fail:
    json_decref(request);
    request = NULL;
done:
    json_decref(history);
    json_decref(tools);
    return request;
}
