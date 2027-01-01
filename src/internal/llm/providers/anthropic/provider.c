#include "internal/llm/factory/provider.h"
#include <ctype.h>
#include <stdint.h>

static const char *an_string(const json_t *v) {
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : NULL;
}

static int an_is(const json_t *v, const char *s) {
    const char *value = an_string(v);
    return value && !strcmp(value, s);
}

static int an_missing(const json_t *v) {
    return !v || json_is_null(v);
}

static int an_cache(json_t *v, int long_cache) {
    json_t *control = long_cache ? json_pack("{s:s,s:s}", "type", "ephemeral", "ttl", "1h")
                                 : json_pack("{s:s}", "type", "ephemeral");
    return json_object_set_new(v, "cache_control", control);
}

static json_t *an_text(const char *text) {
    return json_pack("{s:s,s:s}", "type", "text", "text", text);
}

static int an_join(char **out, const char *prefix, const char *text, const char *suffix) {
    size_t a = *out ? strlen(*out) : 0;
    size_t b = strlen(prefix), c = strlen(text), d = strlen(suffix);
    if (b > SIZE_MAX - a || c > SIZE_MAX - a - b || d >= SIZE_MAX - a - b - c) return -1;
    char *joined = realloc(*out, a + b + c + d + 1);
    if (!joined) return -1;
    memcpy(joined + a, prefix, b);
    memcpy(joined + a + b, text, c);
    memcpy(joined + a + b + c, suffix, d + 1);
    *out = joined;
    return 0;
}

static json_t *an_image(const json_t *part) {
    const char *url = an_string(json_object_get(json_object_get(part, "image_url"), "url"));
    if (!url || strncmp(url, "data:image/", 11)) return NULL;
    const char *mime = url + 5, *sep = strchr(mime, ';');
    if (!sep || sep <= url + 11 || strncmp(sep, ";base64,", 8) || !sep[8]) return NULL;
    size_t n = (size_t)(sep - mime), len = strlen(sep + 8);
    if (n > 64 || (len & 3)) return NULL;
    for (size_t i = 6; i < n; i++) {
        unsigned char c = (unsigned char)mime[i];
        if (!isalnum(c) && c != '+' && c != '-' && c != '.') return NULL;
    }
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)sep[8 + i];
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
            (c >= '0' && c <= '9') || c == '+' || c == '/') continue;
        if (c != '=' || i < len - 2 || (i == len - 2 && sep[8 + i + 1] != '=')) return NULL;
    }
    char media[65];
    memcpy(media, mime, n);
    media[n] = '\0';
    return json_pack("{s:s,s:{s:s,s:s,s:s}}", "type", "image", "source",
                     "type", "base64", "media_type", media, "data", sep + 8);
}

static int an_content(json_t *blocks, json_t *content, char **text_only) {
    if (an_missing(content)) return 0;
    if (json_is_string(content)) {
        const char *s = an_string(content);
        if (!s) return -1;
        if (!*s) return 0;
        return text_only ? an_join(text_only, "", s, "") : json_array_append_new(blocks, an_text(s));
    }
    if (!json_is_array(content)) return -1;
    size_t i;
    json_t *part;
    json_array_foreach(content, i, part) {
        json_t *type = json_object_get(part, "type");
        if (an_is(type, "text")) {
            const char *s = an_string(json_object_get(part, "text"));
            if (!s) return -1;
            if (*s && (text_only ? an_join(text_only, "", s, "") : json_array_append_new(blocks, an_text(s)))) return -1;
        } else if (an_is(type, "image_url")) {
            if (!text_only && json_array_append_new(blocks, an_image(part))) return -1;
        } else {
            return -1;
        }
    }
    return 0;
}

static int an_calls(json_t *blocks, json_t *calls) {
    if (an_missing(calls)) return 0;
    if (!json_is_array(calls)) return -1;
    size_t i;
    json_t *call;
    json_array_foreach(calls, i, call) {
        json_t *f = json_object_get(call, "function"), *type = json_object_get(call, "type");
        const char *id = an_string(json_object_get(call, "id"));
        const char *name = an_string(json_object_get(f, "name"));
        if (!id || !*id || !name || !*name || (type && !an_is(type, "function"))) return -1;
        json_t *args = json_object_get(f, "arguments");
        const char *raw = an_string(args);
        if (json_is_string(args) && !raw) return -1;
        json_t *input = raw ? json_loadb(raw, json_string_length(args), JSON_REJECT_DUPLICATES, NULL) : NULL;
        if (!json_is_object(input)) {
            json_decref(input);
            input = json_object();
        }
        json_t *block = input ? json_pack("{s:s,s:s,s:s,s:O}", "type", "tool_use", "id", id,
                                          "name", name, "input", input) : NULL;
        json_decref(input);
        if (json_array_append_new(blocks, block)) return -1;
    }
    return 0;
}

static int an_result(json_t *blocks, json_t *msg) {
    const char *id = an_string(json_object_get(msg, "tool_call_id"));
    json_t *error = json_object_get(msg, "is_error");
    if (!id || !*id || (error && !json_is_boolean(error))) return -1;
    json_t *content = json_array(), *result = NULL;
    if (content && !an_content(content, json_object_get(msg, "content"), NULL)) {
        result = json_pack("{s:s,s:s,s:b}", "type", "tool_result", "tool_use_id", id, "is_error", json_is_true(error));
        if (result && json_array_size(content) && json_object_set(result, "content", content)) {
            json_decref(result);
            result = NULL;
        }
    }
    json_decref(content);
    return json_array_append_new(blocks, result);
}

static int an_turn(json_t *messages, const char *role, json_t *blocks, int tool_result) {
    if (!json_array_size(blocks)) return 0;
    json_t *last = json_array_get(messages, json_array_size(messages) - 1);
    if (!an_is(json_object_get(last, "role"), role)) {
        return json_array_append_new(messages, json_pack("{s:s,s:O}", "role", role, "content", blocks));
    }
    json_t *dest = json_object_get(last, "content");
    if (!tool_result) return json_array_extend(dest, blocks);
    // Anthropic requires tool results before any user text in the same turn.
    size_t pos = 0;
    while (an_is(json_object_get(json_array_get(dest, pos), "type"), "tool_result")) pos++;
    size_t i;
    json_t *block;
    json_array_foreach(blocks, i, block) {
        if (an_is(json_object_get(block, "type"), "tool_result")) {
            if (json_array_insert(dest, pos++, block)) return -1;
        } else if (json_array_append(dest, block)) return -1;
    }
    return 0;
}

static int an_developer(json_t *blocks, const char *developer, int prepend) {
    char *text = NULL;
    int rc = -1;
    size_t i;
    json_t *part;
    if (an_join(&text, "<developer>\n", developer, "\n</developer>")) goto done;
    if (!prepend) {
        rc = json_array_append_new(blocks, an_text(text));
        goto done;
    }
    if (an_join(&text, "", "\n\n", "")) goto done;
    json_array_foreach(blocks, i, part) {
        if (an_is(json_object_get(part, "type"), "text")) {
            if (an_join(&text, "", an_string(json_object_get(part, "text")), "")) goto done;
            rc = json_array_set_new(blocks, i, an_text(text));
            goto done;
        }
    }
    size_t pos = 0;
    while (an_is(json_object_get(json_array_get(blocks, pos), "type"), "tool_result")) pos++;
    rc = json_array_insert_new(blocks, pos, an_text(text));
done:
    free(text);
    return rc;
}

static int an_flush_developer(json_t *messages, const char *developer) {
    json_t *blocks = json_array();
    int rc = !blocks || an_developer(blocks, developer, 0) || an_turn(messages, "user", blocks, 0);
    json_decref(blocks);
    return rc;
}

static int an_messages(json_t *out, json_t *messages, int long_cache) {
    json_t *turns = json_array(), *blocks = NULL;
    char *system = NULL, *developer = NULL, *text = NULL;
    int rc = -1, assistant_ended = 0;
    if (!turns || !json_is_array(messages)) goto done;
    size_t i;
    json_t *msg;
    json_array_foreach(messages, i, msg) {
        const char *role = an_string(json_object_get(msg, "role"));
        json_t *content = json_object_get(msg, "content");
        if (!role) goto done;
        assistant_ended = !strcmp(role, "assistant");
        if (!strcmp(role, "system") || !strcmp(role, "developer")) {
            int sys = !strcmp(role, "system");
            char **dest = sys ? &system : &developer;
            if (an_content(NULL, content, &text)) goto done;
            if ((sys || text) && an_join(dest, *dest ? "\n\n" : "", text ? text : "", "")) goto done;
            free(text);
            text = NULL;
            continue;
        }
        int result = !strcmp(role, "tool");
        if (!assistant_ended && !result && strcmp(role, "user")) goto done;
        blocks = json_array();
        if (!blocks) goto done;
        if (result ? an_result(blocks, msg) : an_content(blocks, content, NULL)) goto done;
        if (assistant_ended && an_calls(blocks, json_object_get(msg, "tool_calls"))) goto done;
        if (developer) {
            if (assistant_ended ? an_flush_developer(turns, developer) : an_developer(blocks, developer, 1)) goto done;
            free(developer);
            developer = NULL;
        }
        if (an_turn(turns, assistant_ended ? "assistant" : "user", blocks, result)) goto done;
        json_decref(blocks);
        blocks = NULL;
    }
    if (developer && an_flush_developer(turns, developer)) goto done;
    if (assistant_ended) {
        blocks = json_array();
        if (!blocks || json_array_append_new(blocks, an_text("Continue from the conversation state above.")) ||
            an_turn(turns, "user", blocks, 0)) goto done;
    }
    size_t count = json_array_size(turns);
    if (!count) goto done;
    json_t *last = json_object_get(json_array_get(turns, count - 1), "content");
    json_t *block = json_array_get(last, json_array_size(last) - 1);
    if (!an_is(json_object_get(block, "type"), "tool_use") && an_cache(block, long_cache)) goto done;
    if (system && *system) {
        json_t *sys = an_text(system);
        json_t *arr = json_array();
        int failed = !sys || !arr || an_cache(sys, long_cache) || json_array_append(arr, sys) || json_object_set(out, "system", arr);
        json_decref(sys);
        json_decref(arr);
        if (failed) goto done;
    }
    rc = json_object_set(out, "messages", turns);
done:
    free(system);
    free(developer);
    free(text);
    json_decref(blocks);
    json_decref(turns);
    return rc;
}

static int an_schema_strings(json_t *value, unsigned depth) {
    if (depth == 128) return -1;
    json_t *child;
    if (json_is_object(value)) {
        for (void *iter = json_object_iter(value); iter; iter = json_object_iter_next(value, iter)) {
            if (an_schema_strings(json_object_iter_value(iter), depth + 1)) return -1;
        }
    } else if (json_is_array(value)) {
        size_t i;
        json_array_foreach(value, i, child) if (an_schema_strings(child, depth + 1)) return -1;
    } else if (json_is_string(value) && !an_string(value)) {
        return -1;
    }
    return 0;
}

static json_t *an_tool(json_t *tool) {
    json_t *f = json_object_get(tool, "function");
    const char *name = an_string(json_object_get(f, "name"));
    json_t *desc = json_object_get(f, "description"), *params = json_object_get(f, "parameters");
    if (!an_is(json_object_get(tool, "type"), "function") || !name || !*name ||
        (desc && !an_string(desc)) || (!an_missing(params) && !json_is_object(params))) return NULL;
    json_t *props = json_object_get(params, "properties"), *required = json_object_get(params, "required");
    if ((!an_missing(props) && (!json_is_object(props) || an_schema_strings(props, 0))) ||
        (!an_missing(required) && !json_is_array(required))) return NULL;
    size_t i;
    json_t *field;
    json_array_foreach(required, i, field) if (!an_string(field)) return NULL;
    json_t *result = NULL, *schema = json_pack("{s:s}", "type", "object");
    if (schema && (an_missing(props) || !json_object_set(schema, "properties", props)) &&
        (an_missing(required) || !json_object_set(schema, "required", required))) {
        result = json_pack("{s:s,s:O}", "name", name, "input_schema", schema);
        if (result && json_string_length(desc) && json_object_set(result, "description", desc)) {
            json_decref(result);
            result = NULL;
        }
    }
    json_decref(schema);
    return result;
}

static json_t *an_choice(json_t *body) {
    json_t *choice = json_object_get(body, "tool_choice");
    if (an_is(choice, "none")) return json_pack("{s:s}", "type", "none");
    if (an_is(choice, "required")) return json_pack("{s:s}", "type", "any");
    if (an_missing(choice) || an_is(choice, "auto")) {
        json_t *parallel = json_object_get(body, "parallel_tool_calls");
        if (parallel && !json_is_boolean(parallel)) return NULL;
        return json_pack("{s:s,s:b}", "type", "auto", "disable_parallel_tool_use", !json_is_true(parallel));
    }
    const char *name = an_string(json_object_get(json_object_get(choice, "function"), "name"));
    return an_is(json_object_get(choice, "type"), "function") && name && *name ?
        json_pack("{s:s,s:s}", "type", "tool", "name", name) : NULL;
}

static int an_tools(json_t *out, json_t *body, int thinking, int long_cache) {
    json_t *specs = json_object_get(body, "tools");
    int search = json_is_true(json_object_get(body, "term_native_search"));
    if (!an_missing(specs) && !json_is_array(specs)) return -1;
    if (!search && !json_array_size(specs)) return 0;
    json_t *tools = json_array();
    if (!tools) return -1;
    size_t i;
    json_t *spec;
    int rc = -1;
    if (search && (json_array_append_new(tools, json_pack("{s:s,s:s,s:i}",
        "type", "web_search_20250305", "name", "web_search", "max_uses", 5)) ||
        json_array_append_new(tools, json_pack("{s:s,s:s,s:i}",
        "type", "web_fetch_20250910", "name", "web_fetch", "max_uses", 3)))) goto done;
    json_array_foreach(specs, i, spec) {
        if (json_array_append_new(tools, an_tool(spec))) goto done;
    }
    if (an_cache(json_array_get(tools, json_array_size(tools) - 1), long_cache) || json_object_set(out, "tools", tools)) goto done;
    if (!thinking && json_array_size(specs) && json_object_set_new(out, "tool_choice", search ?
        json_pack("{s:s,s:b}", "type", "auto", !json_is_true(json_object_get(body, "parallel_tool_calls"))) :
        an_choice(body))) goto done;
    rc = 0;
done:
    json_decref(tools);
    return rc;
}

static int an_suffix(char *model, const char *suffix) {
    size_t n = strlen(model), tail = strlen(suffix);
    if (n <= tail || strcmp(model + n - tail, suffix)) return 0;
    model[n - tail] = '\0';
    return 1;
}

static void an_version(const char *model, int *major, int *minor) {
    static const char *families[] = {"claude-opus-", "claude-sonnet-", "claude-haiku-", "claude-fable-", "claude-mythos-"};
    for (size_t i = 0; i < sizeof families / sizeof *families; i++) {
        size_t n = strlen(families[i]);
        if (strncmp(model, families[i], n)) continue;
        char *end;
        long v = strtol(model + n, &end, 10);
        if (end != model + n && v > 0 && v < 100 && (!*end || *end == '-')) {
            *major = (int)v;
            if (*end == '-') {
                v = strtol(end + 1, &end, 10);
                if (v >= 0 && v < 100 && (!*end || *end == '-')) *minor = (int)v;
            }
        }
        break;
    }
}

json_t *provider_anthropic_request(json_t *body, json_t *entry) {
    (void)entry;
    const char *model = an_string(json_object_get(body, "model"));
    if (!model || !*model || !provider_valid_model(model)) return NULL;
    size_t len = strlen(model);
    char *wire_model = malloc(len + 1), *effort = NULL;
    json_t *out = NULL;
    if (!wire_model) return NULL;
    memcpy(wire_model, model, len + 1);
    static const char *efforts[] = {"-low", "-medium", "-high", "-xhigh", "-max"};
    const char *suffix_effort = NULL;
    if (!strncmp(model, "claude-", 7)) {
        for (size_t i = 0; i < sizeof efforts / sizeof *efforts; i++) {
            if (an_suffix(wire_model, efforts[i])) {
                suffix_effort = efforts[i] + 1;
                break;
            }
        }
    }
    int thinking = an_suffix(wire_model, "-thinking");
    an_suffix(wire_model, "-1m");
    int major = 0, minor = 0;
    an_version(wire_model, &major, &minor);
    int adaptive = thinking && strncmp(wire_model, "claude-3", 8) &&
        (!major || major > 4 || (major == 4 && minor >= 6));
    json_int_t budget = thinking && !adaptive ? 10000 : 0;
    json_t *limit = json_object_get(body, "max_completion_tokens");
    if (!an_missing(limit) && !json_is_integer(limit)) goto fail;
    if (json_integer_value(limit) <= 0) limit = json_object_get(body, "max_tokens");
    if (!an_missing(limit) && !json_is_integer(limit)) goto fail;
    json_int_t max = json_integer_value(limit);
    if (max > 0 && budget >= max) budget = max - 1;
    if (max <= 0) max = adaptive || budget ? 16000 : 4096;
    out = json_pack("{s:s,s:I,s:b}", "model", wire_model, "max_tokens", max, "stream", 1);
    int long_cache = an_is(json_object_get(body, "_term_chat_cache_ttl"), "1h");
    if (!out || an_messages(out, json_object_get(body, "messages"), long_cache) ||
        an_tools(out, body, budget > 0 || adaptive, long_cache)) goto fail;
    if (adaptive || major >= 5) {
        json_t *t = (major >= 5 || (major == 4 && minor >= 7)) ?
            json_pack("{s:s,s:s}", "type", "adaptive", "display", "summarized") :
            json_pack("{s:s}", "type", "adaptive");
        if (json_object_set_new(out, "thinking", t)) goto fail;
    } else if (budget && json_object_set_new(out, "thinking", json_pack("{s:s,s:I}", "type", "enabled", "budget_tokens", budget))) {
        goto fail;
    }
    json_t *requested = json_object_get(body, "reasoning_effort");
    const char *raw = an_string(requested);
    if (!an_missing(requested) && !raw) goto fail;
    if (raw) {
        while (isspace((unsigned char)*raw)) raw++;
        size_t n = strlen(raw);
        while (n && isspace((unsigned char)raw[n - 1])) n--;
        if (n) {
            effort = malloc(n + 1);
            if (!effort) goto fail;
            for (size_t i = 0; i < n; i++) effort[i] = (char)tolower((unsigned char)raw[i]);
            effort[n] = '\0';
            suffix_effort = effort;
        }
    }
    if (suffix_effort && json_object_set_new(out, "output_config", json_pack("{s:s}", "effort", suffix_effort))) goto fail;
    free(effort);
    free(wire_model);
    return out;
fail:
    json_decref(out);
    free(effort);
    free(wire_model);
    return NULL;
}
