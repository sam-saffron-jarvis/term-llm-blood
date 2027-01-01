#include "internal/llm/factory/provider.h"
#include <errno.h>

static bool present(json_t *value) {
    return value && !json_is_null(value);
}

static bool string_ok(json_t *value) {
    const char *text = json_string_value(value);
    return text && !memchr(text, '\0', json_string_length(value));
}

static bool string_is(json_t *value, const char *literal) {
    return string_ok(value) && !strcmp(json_string_value(value), literal);
}

// Bound nesting and reject embedded NULs even when the caller constructed the
// Jansson tree directly rather than decoding it with json_loadb.
static bool bounded_json(json_t *value, unsigned depth, size_t *budget) {
    if (!value || depth > 64 || !*budget) return false;
    --*budget;
    if (json_is_string(value)) {
        size_t n = json_string_length(value);
        if (n > *budget || !string_ok(value)) return false;
        *budget -= n;
    } else if (json_is_array(value)) {
        size_t i;
        json_t *item;
        json_array_foreach(value, i, item)
            if (!bounded_json(item, depth + 1, budget)) return false;
    } else if (json_is_object(value)) {
        const char *key;
        size_t n;
        json_t *item;
        json_object_keylen_foreach(value, key, n, item) {
            if (n > *budget || memchr(key, '\0', n)) return false;
            *budget -= n;
            if (!bounded_json(item, depth + 1, budget)) return false;
        }
    }
    return true;
}

// The native YAML snapshot keeps non-boolean scalars as strings.
static json_int_t positive_cap(json_t *block) {
    json_t *value = json_object_get(block, "max_output_tokens");
    if (!string_ok(value)) return 0;
    const char *s = json_string_value(value);
    if (*s < '0' || *s > '9') return 0;
    char *end;
    errno = 0;
    long long n = strtoll(s, &end, 10);
    return !errno && !*end && n > 0 ? (json_int_t)n : 0;
}

static bool model_named(json_t *row, const char *model) {
    return string_is(json_object_get(row, "id"), model) ||
           string_is(json_object_get(row, "alias"), model);
}

static bool effort_suffix(const char *model, const char *effort, size_t *base_size) {
    size_t n = strlen(model), m = strlen(effort);
    if (!m || n <= m + 1 || model[n - m - 1] != '-' || strcmp(model + n - m, effort)) return false;
    *base_size = n - m - 1;
    return true;
}

// Return the configured row, canonical wire ID, and selected effort. Exact
// configured names take precedence over suffix interpretation, as in Go.
static json_t *custom_model(json_t *models, const char *model, json_t **wire_id,
                            const char **suffix, size_t *base_size) {
    json_t *row;
    size_t i;
    json_array_foreach(models, i, row) {
        if (model_named(row, model)) {
            *wire_id = json_object_get(row, "id");
            return row;
        }
    }
    json_array_foreach(models, i, row) {
        json_t *efforts = json_object_get(row, "reasoning_efforts"), *effort;
        size_t j;
        json_array_foreach(efforts, j, effort) {
            if (!string_ok(effort) || !effort_suffix(model, json_string_value(effort), base_size)) continue;
            const char *keys[] = {"id", "alias"};
            for (size_t k = 0; k < sizeof keys / sizeof *keys; ++k) {
                json_t *name = json_object_get(row, keys[k]);
                if (string_ok(name) && json_string_length(name) == *base_size &&
                    !memcmp(json_string_value(name), model, *base_size)) {
                    *wire_id = json_object_get(row, "id");
                    *suffix = json_string_value(effort);
                    return row;
                }
            }
        }
    }
    static const char *const standard[] = {"minimal", "medium", "xhigh", "high", "low", "max"};
    for (size_t j = 0; j < sizeof standard / sizeof *standard; ++j) {
        if (!effort_suffix(model, standard[j], base_size)) continue;
        // A configured base with no matching advertised effort stays literal.
        json_array_foreach(models, i, row) {
            json_t *id = json_object_get(row, "id"), *alias = json_object_get(row, "alias");
            if ((string_ok(id) && json_string_length(id) == *base_size && !memcmp(json_string_value(id), model, *base_size)) ||
                (string_ok(alias) && json_string_length(alias) == *base_size && !memcmp(json_string_value(alias), model, *base_size)))
                return NULL;
        }
        *suffix = standard[j];
        break;
    }
    return NULL;
}

static bool effort_is(const char *effort, const char *name) {
    return effort && !strcasecmp(effort, name);
}

static int vllm_controls(json_t *request, json_t *entry, json_t *model_config, const char *effort) {
    const char *override = json_string_value(json_object_get(entry, "vllm_thinking_param"));
    const char *model = json_string_value(json_object_get(request, "model"));
    bool deepseek = effort_is(override, "thinking") || effort_is(override, "think") || effort_is(override, "deepseek");
    if (!deepseek && !effort_is(override, "enable_thinking") && !effort_is(override, "enable-thinking") && !effort_is(override, "qwen")) {
        for (const char *p = model; *p && !deepseek; ++p) deepseek = !strncasecmp(p, "deepseek", 8);
    }
    bool advertised = json_array_size(json_object_get(model_config, "reasoning_efforts")) != 0;
    bool enabled = effort && *effort && !effort_is(effort, "default") && !effort_is(effort, "none") &&
        !effort_is(effort, "off") && !effort_is(effort, "false") &&
        (!effort_is(effort, "minimal") || (deepseek && advertised));
    const char *key = deepseek ? "thinking" : "enable_thinking";
    if (json_object_set_new(request, "chat_template_kwargs", json_pack("{s:b}", key, enabled))) return -1;
    if (!enabled) { json_object_del(request, "reasoning_effort"); return 0; }
    bool high = effort_is(effort, "high"), max = effort_is(effort, "max") || effort_is(effort, "xhigh");
    if (deepseek) {
        const char *wire = advertised ? effort : (max ? "max" : "high");
        return json_object_set_new(request, "reasoning_effort", json_string(wire));
    }
    int budget = high || max ? 10000 : effort_is(effort, "medium") ? 4096 : effort_is(effort, "low") ? 1024 : 0;
    json_object_del(request, "reasoning_effort");
    return budget ? json_object_set_new(request, "thinking_token_budget", json_integer(budget)) : 0;
}

static int apply_custom_controls(json_t *request, json_t *entry, const char *type) {
    if (strcmp(type, "openai_compatible") && strcmp(type, "vllm")) return 0;
    const char *model = json_string_value(json_object_get(request, "model"));
    json_t *wire_id = NULL;
    const char *suffix = NULL;
    size_t base_size = 0;
    json_t *model_config = custom_model(json_object_get(entry, "models"), model, &wire_id, &suffix, &base_size);
    if (string_ok(wire_id) && json_string_length(wire_id)) {
        if (!provider_allowed(entry, json_string_value(wire_id)) || json_object_set(request, "model", wire_id)) return -1;
    } else if (suffix) {
        json_t *base = json_stringn(model, base_size);
        if (!base) return -1;
        bool allowed = provider_allowed(entry, json_string_value(base));
        int rc = allowed ? json_object_set(request, "model", base) : -1;
        json_decref(base);
        if (rc) return -1;
    }
    json_int_t cap = positive_cap(model_config);
    if (!cap) cap = positive_cap(entry);
    json_int_t requested = json_integer_value(json_object_get(request, "max_tokens"));
    if (cap && (requested <= 0 || requested > cap) &&
        json_object_set_new(request, "max_tokens", json_integer(cap))) return -1;

    json_t *default_effort = json_object_get(model_config, "default_reasoning_effort");
    json_t *chosen = json_object_get(request, "reasoning_effort");
    const char *effort = suffix ? suffix :
        string_ok(default_effort) ? json_string_value(default_effort) : NULL;
    if (string_ok(chosen) && json_string_length(chosen)) effort = json_string_value(chosen);
    if (!strcmp(type, "vllm")) return vllm_controls(request, entry, model_config, effort);
    if (effort && *effort && (!chosen || string_is(chosen, "")))
        return json_object_set_new(request, "reasoning_effort", json_string(effort));
    return 0;
}

json_t *provider_chat_request(json_t *body, json_t *entry, const char *type) {
    size_t budget = GPT_LIMIT;
    if (!json_is_object(body) || !bounded_json(body, 0, &budget)) return NULL;
    json_t *model = json_object_get(body, "model");
    json_t *messages = json_object_get(body, "messages");
    json_t *tools = json_object_get(body, "tools");
    json_t *n = json_object_get(body, "n");
    json_t *omit_usage = json_object_get(entry, "no_stream_options");
    if (!json_is_string(model) || !json_string_length(model) ||
        !json_array_size(messages) || (present(tools) && !json_is_array(tools)) ||
        (n && (!json_is_integer(n) || json_integer_value(n) != 1)) ||
        (present(omit_usage) && !json_is_boolean(omit_usage))) return NULL;
    size_t i;
    json_t *message;
    json_array_foreach(messages, i, message) {
        json_t *role = json_object_get(message, "role");
        json_t *content = json_object_get(message, "content");
        if (!json_string_length(role) ||
            (present(content) && !json_is_string(content) && !json_is_array(content)) ||
            (!present(content) && !string_is(role, "assistant"))) return NULL;
        if (string_is(role, "tool") && !json_string_length(json_object_get(message, "tool_call_id")))
            return NULL;
        size_t j;
        json_t *part;
        json_array_foreach(content, j, part)
            if (!json_string_length(json_object_get(part, "type"))) return NULL;
    }
    json_t *tool;
    json_array_foreach(tools, i, tool) {
        json_t *kind = json_object_get(tool, "type");
        if (!json_string_length(kind) || (string_is(kind, "function") &&
            !json_string_length(json_object_get(json_object_get(tool, "function"), "name")))) return NULL;
    }

    // The input already includes the active prompt and the full replay history.
    // Preserve their order and tool IDs, without prepending or rebuilding them.
    json_t *request = json_copy(body);
    if (!request) return NULL;
    if (apply_custom_controls(request, entry, type) ||
        json_object_set(request, "stream", json_true()) ||
        (!json_is_true(omit_usage) && json_object_set_new(request, "stream_options",
            json_pack("{s:b}", "include_usage", 1)))) {
        json_decref(request);
        return NULL;
    }
    if (json_is_true(omit_usage)) json_object_del(request, "stream_options");
    return request;
}

static int add_text(json_t *out, const char *key, json_t *value, size_t *bytes) {
    if (!present(value)) return 0;
    if (!string_ok(value)) return -1;
    size_t n = json_string_length(value);
    if (n > GPT_LIMIT - *bytes) return -1;
    *bytes += n;
    return n ? json_object_set(out, key, value) : 0;
}

static int add_content(json_t *out, json_t *content, size_t *bytes) {
    if (!json_is_array(content)) return add_text(out, "content", content, bytes);
    json_t *parts = json_array();
    if (!parts) return -1;
    int rc = -1;
    size_t i;
    json_t *part;
    json_array_foreach(content, i, part) {
        json_t *type = json_object_get(part, "type");
        if (!json_is_string(type) || !json_string_length(type)) goto done;
        if (!string_is(type, "text")) continue;
        json_t *text = json_object_get(part, "text");
        if (!string_ok(text)) goto done;
        size_t n = json_string_length(text);
        if (n > GPT_LIMIT - *bytes) goto done;
        *bytes += n;
        if (n && json_array_append_new(parts, json_pack("{s:s,s:O}", "type", "text", "text", text)))
            goto done;
    }
    rc = json_array_size(parts) ? json_object_set(out, "content", parts) : 0;
done:
    json_decref(parts);
    return rc;
}

static int add_call(json_t *calls, json_t *item, size_t position, bool whole) {
    if (!json_is_object(item)) return -1;
    json_t *index = json_object_get(item, "index");
    json_t *id = json_object_get(item, "id");
    json_t *type = json_object_get(item, "type");
    json_t *fn = json_object_get(item, "function");
    json_t *name = json_object_get(fn, "name");
    json_t *args = json_object_get(fn, "arguments");
    if ((present(index) && (!json_is_integer(index) || json_integer_value(index) < 0)) ||
        (present(type) && !string_is(type, "function")) ||
        (present(fn) && !json_is_object(fn)) ||
        (present(id) && !string_ok(id)) || (present(name) && !string_ok(name)) ||
        (present(args) && !string_ok(args)) ||
        (whole && (!json_string_length(id) || !json_string_length(name) || !json_is_string(args))) ||
        (!json_string_length(id) && !json_string_length(name) && !json_is_string(args))) return -1;

    // Argument fragments are not necessarily standalone JSON. Leave assembly
    // and validation to the consumer, and never synthesize or rewrite IDs.
    json_t *call = json_object(), *function = json_object();
    int rc = -1;
    if (!call || !function ||
        (present(index) && json_object_set(call, "index", index)) ||
        (whole && !present(index) && json_object_set_new(call, "index", json_integer((json_int_t)position))) ||
        (present(id) && json_object_set(call, "id", id)) ||
        (present(type) && json_object_set(call, "type", type)) ||
        (present(name) && json_object_set(function, "name", name)) ||
        (present(args) && json_object_set(function, "arguments", args)) ||
        (json_object_size(function) && json_object_set(call, "function", function))) goto done;
    rc = json_array_append(calls, call);
done:
    json_decref(call);
    json_decref(function);
    return rc;
}

static int add_calls(json_t *out, json_t *value, bool whole) {
    if (!present(value)) return 0;
    if (!json_is_array(value)) return -1;
    if (!json_array_size(value)) return 0;
    json_t *calls = json_array();
    if (!calls) return -1;
    int rc = -1;
    size_t i;
    json_t *item;
    json_array_foreach(value, i, item)
        if (add_call(calls, item, i, whole)) goto done;
    rc = json_object_set(out, "tool_calls", calls);
done:
    json_decref(calls);
    return rc;
}

static int copy_counts(json_t *out, json_t *in, const char *const *keys) {
    for (; *keys; ++keys) {
        json_t *count = json_object_get(in, *keys);
        if (!present(count)) continue;
        if (!json_is_integer(count) || json_integer_value(count) < 0 ||
            json_object_set(out, *keys, count)) return -1;
    }
    return 0;
}

static int copy_details(json_t *out, json_t *in, const char *key, const char *const *keys) {
    json_t *details = json_object_get(in, key);
    if (!present(details)) return 0;
    if (!json_is_object(details)) return -1;
    json_t *copy = json_object();
    if (!copy) return -1;
    int rc = copy_counts(copy, details, keys);
    if (!rc && json_object_size(copy)) rc = json_object_set(out, key, copy);
    json_decref(copy);
    return rc;
}

static int copy_usage(json_t *out, json_t *in) {
    static const char *const tokens[] = {"prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", NULL};
    static const char *const prompt[] = {"cached_tokens", "cache_creation_input_tokens", "audio_tokens", NULL};
    static const char *const completion[] = {"reasoning_tokens", "audio_tokens", "accepted_prediction_tokens",
        "rejected_prediction_tokens", NULL};
    if (!present(in)) return 0;
    if (!json_is_object(in)) return -1;
    if (copy_counts(out, in, tokens) || copy_details(out, in, "prompt_tokens_details", prompt) ||
        copy_details(out, in, "completion_tokens_details", completion)) return -1;
    return 0;
}

int provider_chat_event(Gpt *s, json_t *event) {
    size_t budget = GPT_LIMIT;
    if (s->failed || !json_is_object(event) || !bounded_json(event, 0, &budget) ||
        present(json_object_get(event, "error"))) return -1;
    json_t *choices = json_object_get(event, "choices");
    if ((choices && !json_is_array(choices)) || json_array_size(choices) > 1) return -1;

    json_t *normalized = json_object(), *usage = json_object();
    const char *finish = NULL;
    size_t text_bytes = s->text_bytes, reasoning_bytes = s->reasoning_bytes;
    int rc = -1;
    if (!normalized || !usage || copy_usage(usage, json_object_get(event, "usage"))) goto done;

    json_t *choice = json_array_get(choices, 0);
    if (choice) {
        if (s->completed || !json_is_object(choice)) goto done;
        json_t *index = json_object_get(choice, "index");
        if (present(index) && (!json_is_integer(index) || json_integer_value(index) != 0)) goto done;
        json_t *reason = json_object_get(choice, "finish_reason");
        if (present(reason) && !string_ok(reason)) goto done;
        if (json_string_length(reason)) {
            static const char *const reasons[] = {"stop", "tool_calls", "length", "content_filter"};
            for (size_t i = 0; i < sizeof reasons / sizeof *reasons; ++i)
                if (string_is(reason, reasons[i])) finish = reasons[i];
            if (!finish) goto done;
        }

        json_t *delta = json_object_get(choice, "delta");
        json_t *message = json_object_get(choice, "message");
        bool whole = present(message);
        if (whole && (!finish || present(delta) || json_object_get(s->calls, "chat_delta"))) goto done;
        json_t *payload = whole ? message : delta;
        if (present(payload)) {
            if (!json_is_object(payload) || present(json_object_get(payload, "function_call"))) goto done;
            json_t *role = json_object_get(payload, "role");
            if (present(role) && !string_is(role, "assistant")) goto done;
            json_t *primary = json_object_get(payload, "reasoning");
            json_t *alternate = json_object_get(payload, "reasoning_content");
            if ((present(primary) && !string_ok(primary)) ||
                (present(alternate) && !string_ok(alternate)) ||
                add_text(normalized, "reasoning_content", json_string_length(primary) ? primary : alternate,
                         &reasoning_bytes) ||
                add_content(normalized, json_object_get(payload, "content"), &text_bytes) ||
                add_text(normalized, "refusal", json_object_get(payload, "refusal"), &text_bytes) ||
                add_calls(normalized, json_object_get(payload, "tool_calls"), whole)) goto done;
        } else if (!finish) goto done;
    } else if (!json_object_size(usage) && !json_object_get(event, "usage")) goto done;

    // finish_reason completes the choice, not the SSE transport. The framer
    // handles [DONE]; usage-only records are still legal after the choice ends.
    bool has_delta = json_object_size(normalized) != 0;
    bool has_usage = json_object_size(usage) != 0;
    if (has_delta && !finish && json_object_set(s->calls, "chat_delta", json_true())) goto done;
    rc = (has_delta || has_usage || finish) ? gpt_emit(s, normalized, finish, has_usage ? usage : NULL) : 0;
    if (!rc) {
        s->text_bytes = text_bytes;
        s->reasoning_bytes = reasoning_bytes;
        if (finish) s->completed = true;
    }
done:
    json_decref(normalized);
    json_decref(usage);
    return rc;
}
