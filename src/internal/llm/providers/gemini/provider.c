#include "internal/llm/factory/provider.h"
#include <limits.h>

static int is_string(json_t *value, const char *expected) {
    return json_is_string(value) && json_string_length(value) == strlen(expected) &&
           !memcmp(json_string_value(value), expected, strlen(expected));
}

static int nonempty(json_t *value) {
    return json_is_string(value) && json_string_length(value) != 0;
}

// The transport also caps the serialized request. Bound recursive validation and
// reject embedded NULs even in schemas (which are forwarded without rewriting).
static int validate_json(json_t *value, unsigned depth, size_t *remaining) {
    if (depth > 64 || !*remaining) return -1;
    --*remaining;
    if (json_is_string(value)) {
        size_t len = json_string_length(value);
        if (len > *remaining || memchr(json_string_value(value), 0, len)) return -1;
        *remaining -= len;
    } else if (json_is_array(value)) {
        size_t i;
        json_t *item;
        json_array_foreach(value, i, item) {
            if (validate_json(item, depth + 1, remaining)) return -1;
        }
    } else if (json_is_object(value)) {
        void *iter = json_object_iter(value);
        for (; iter; iter = json_object_iter_next(value, iter)) {
            const char *key = json_object_iter_key(iter);
            size_t len = json_object_iter_key_len(iter);
            if (len > *remaining || memchr(key, 0, len)) return -1;
            *remaining -= len;
            if (validate_json(json_object_iter_value(iter), depth + 1, remaining)) return -1;
        }
    }
    return 0;
}

static int append_text(json_t *parts, json_t *text) {
    if (!json_is_string(text)) return -1;
    if (!json_string_length(text)) return 0;
    return json_array_append_new(parts, json_pack("{s:O}", "text", text));
}

static int base64_char(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
           (c >= '0' && c <= '9') || c == '+' || c == '/';
}

static int append_image(json_t *parts, json_t *image_url) {
    const char *url = json_string_value(json_object_get(image_url, "url"));
    // Blood supplies local attachments as data URLs. Never fetch or forward a
    // remote URL as if it were a Gemini Files API reference.
    if (!url || strncmp(url, "data:image/", 11)) return -1;
    const char *mime = url + 5;
    const char *end = strchr(mime, ';');
    if (!end || end == url + 11 || end - mime > 64 || strncmp(end, ";base64,", 8)) return -1;
    for (const char *p = url + 11; p < end; ++p) {
        unsigned char c = (unsigned char)*p;
        if ((!base64_char(c) || c == '+' || c == '/') && c != '-' && c != '.' && c != '_') return -1;
    }
    const char *data = end + 8;
    size_t len = strlen(data);
    if (!len || len % 4) return -1;
    size_t n = len;
    if (data[n - 1] == '=') --n;
    if (data[n - 1] == '=') --n;
    for (size_t i = 0; i < n; ++i) if (!base64_char((unsigned char)data[i])) return -1;
    return json_array_append_new(parts, json_pack("{s:{s:s%,s:s}}", "inlineData",
        "mimeType", mime, (size_t)(end - mime), "data", data));
}

static int append_content(json_t *parts, json_t *content, int allow_images) {
    if (json_is_string(content)) return append_text(parts, content);
    if (!json_is_array(content)) return -1;
    size_t i;
    json_t *part;
    json_array_foreach(content, i, part) {
        json_t *type = json_object_get(part, "type");
        if (is_string(type, "text")) {
            if (append_text(parts, json_object_get(part, "text"))) return -1;
        } else if (allow_images && is_string(type, "image_url")) {
            if (append_image(parts, json_object_get(part, "image_url"))) return -1;
        } else return -1;
    }
    return 0;
}

static int set_signature(json_t *part, json_t *source) {
    json_t *signature = json_object_get(source, "thoughtSignature");
    if (!signature) signature = json_object_get(source, "thought_signature");
    if (!signature || json_is_null(signature)) return 0;
    return nonempty(signature) ? json_object_set(part, "thoughtSignature", signature) : -1;
}

static int append_calls(json_t *parts, json_t *calls, json_t *pending) {
    if (!calls || json_is_null(calls)) return 0;
    if (!json_is_array(calls)) return -1;
    size_t i;
    json_t *call;
    json_array_foreach(calls, i, call) {
        json_t *id = json_object_get(call, "id");
        json_t *fn = json_object_get(call, "function");
        json_t *name = json_object_get(fn, "name");
        json_t *raw = json_object_get(fn, "arguments");
        if (!is_string(json_object_get(call, "type"), "function") || !nonempty(id) ||
            !nonempty(name) || !json_is_string(raw)) return -1;
        const char *key = json_string_value(id);
        if (json_object_get(pending, key) || json_object_set(pending, key, name)) return -1;

        json_t *args = json_string_length(raw)
            ? json_loadb(json_string_value(raw), json_string_length(raw), JSON_REJECT_DUPLICATES, NULL)
            : json_object();
        size_t remaining = GPT_LIMIT;
        json_t *part = json_is_object(args) && !validate_json(args, 0, &remaining)
            ? json_pack("{s:{s:O,s:O,s:O}}", "functionCall", "id", id, "name", name, "args", args)
            : NULL;
        json_decref(args);
        if (!part || set_signature(part, call)) {
            json_decref(part);
            return -1;
        }
        if (json_array_append_new(parts, part)) return -1;
    }
    return 0;
}

static json_t *result_text(json_t *content) {
    if (json_is_string(content)) return json_incref(content);
    if (!json_is_array(content)) return NULL;
    size_t i, len = 0;
    json_t *part;
    json_array_foreach(content, i, part) {
        json_t *text = json_object_get(part, "text");
        if (!is_string(json_object_get(part, "type"), "text") || !json_is_string(text) ||
            json_string_length(text) > GPT_LIMIT - len) return NULL;
        len += json_string_length(text);
    }
    char *buf = malloc(len + 1);
    if (!buf) return NULL;
    size_t offset = 0;
    json_array_foreach(content, i, part) {
        json_t *text = json_object_get(part, "text");
        size_t n = json_string_length(text);
        memcpy(buf + offset, json_string_value(text), n);
        offset += n;
    }
    buf[len] = '\0';
    json_t *text = json_stringn(buf, len);
    free(buf);
    return text;
}

static int append_result(json_t *parts, json_t *message, json_t *pending) {
    json_t *id = json_object_get(message, "tool_call_id");
    if (!nonempty(id)) return -1;
    const char *key = json_string_value(id);
    json_t *name = json_object_get(pending, key);
    if (!name) return -1;
    json_t *text = result_text(json_object_get(message, "content"));
    if (!text) return -1;
    json_t *part = json_pack("{s:{s:O,s:O,s:{s:O}}}", "functionResponse", "id", id,
        "name", name, "response", "output", text);
    json_decref(text);
    if (!part || set_signature(part, message)) {
        json_decref(part);
        return -1;
    }
    if (json_array_append_new(parts, part)) return -1;
    return json_object_del(pending, key);
}

static int set_contents(json_t *request, json_t *messages) {
    if (!json_is_array(messages)) return -1;
    json_t *contents = json_array(), *system = json_array(), *pending = json_object();
    json_t *responses = NULL;
    int status = -1;
    if (!contents || !system || !pending) goto done;
    size_t i;
    json_t *message;
    json_array_foreach(messages, i, message) {
        json_t *role = json_object_get(message, "role");
        json_t *content = json_object_get(message, "content");
        if (is_string(role, "tool")) {
            // Parallel function results belong in a single native user turn.
            if (!responses) {
                responses = json_array();
                if (!responses || json_array_append_new(contents,
                        json_pack("{s:s,s:O}", "role", "user", "parts", responses))) goto done;
            }
            if (append_result(responses, message, pending)) goto done;
            continue;
        }
        if (json_object_size(pending)) goto done;
        json_decref(responses);
        responses = NULL;
        if (is_string(role, "system") || is_string(role, "developer")) {
            if (append_content(system, content, 0)) goto done;
            continue;
        }
        int assistant = is_string(role, "assistant");
        if (!assistant && !is_string(role, "user")) goto done;
        json_t *parts = json_array();
        if (!parts) goto done;
        int invalid = 0;
        if (!assistant || (content && !json_is_null(content))) invalid = append_content(parts, content, !assistant);
        if (!invalid && assistant) invalid = append_calls(parts, json_object_get(message, "tool_calls"), pending);
        if (!invalid && json_array_size(parts)) {
            invalid = json_array_append_new(contents, json_pack("{s:s,s:O}",
                "role", assistant ? "model" : "user", "parts", parts));
        }
        json_decref(parts);
        if (invalid) goto done;
    }
    if (json_object_size(pending) || !json_array_size(contents)) goto done;
    if (json_object_set(request, "contents", contents)) goto done;
    if (json_array_size(system) && json_object_set_new(request, "systemInstruction",
            json_pack("{s:O}", "parts", system))) goto done;
    status = 0;
 done:
    json_decref(responses);
    json_decref(pending);
    json_decref(system);
    json_decref(contents);
    return status;
}

static int set_tools(json_t *request, json_t *tools, json_t *choice) {
    if (tools && !json_is_null(tools) && !json_is_array(tools)) return -1;
    json_t *declarations = json_array();
    if (!declarations) return -1;
    const char *mode = NULL;
    json_t *name_choice = NULL;
    int status = -1, found = 0;
    if (choice && !json_is_null(choice)) {
        if (is_string(choice, "auto")) mode = "AUTO";
        else if (is_string(choice, "none")) mode = "NONE";
        else if (is_string(choice, "required")) mode = "ANY";
        else if (is_string(json_object_get(choice, "type"), "function")) {
            name_choice = json_object_get(json_object_get(choice, "function"), "name");
            if (!nonempty(name_choice)) goto done;
            mode = "ANY";
        } else goto done;
    }
    size_t i;
    json_t *tool;
    json_array_foreach(tools, i, tool) {
        json_t *fn = json_object_get(tool, "function");
        json_t *name = json_object_get(fn, "name");
        json_t *description = json_object_get(fn, "description");
        json_t *schema = json_object_get(fn, "parameters");
        if (!is_string(json_object_get(tool, "type"), "function") || !nonempty(name) ||
            (description && !json_is_string(description)) ||
            (schema && !json_is_null(schema) && !json_is_object(schema))) goto done;
        if (name_choice && json_equal(name_choice, name)) found = 1;
        json_t *declaration = json_pack("{s:O}", "name", name);
        // Native JSON Schema preserves the original schema without coercing it
        // to Gemini's legacy OpenAPI-style Parameters subset.
        if (!declaration || (description && json_object_set(declaration, "description", description)) ||
            (json_is_object(schema) && json_object_set(declaration, "parametersJsonSchema", schema))) {
            json_decref(declaration);
            goto done;
        }
        if (json_array_append_new(declarations, declaration)) goto done;
    }
    if ((name_choice && !found) || (mode && !strcmp(mode, "ANY") && !json_array_size(declarations))) goto done;
    if (json_array_size(declarations)) {
        if (json_object_set_new(request, "tools",
                json_pack("[{s:O}]", "functionDeclarations", declarations))) goto done;
        if (!mode) mode = "AUTO";
        json_t *config = name_choice
            ? json_pack("{s:{s:s,s:[O]}}", "functionCallingConfig", "mode", mode,
                "allowedFunctionNames", name_choice)
            : json_pack("{s:{s:s}}", "functionCallingConfig", "mode", mode);
        if (json_object_set_new(request, "toolConfig", config)) goto done;
    }
    status = 0;
 done:
    json_decref(declarations);
    return status;
}

static int set_generation(json_t *request, json_t *body) {
    json_t *config = json_object();
    if (!config) return -1;
    int status = -1;
    json_t *temp = json_object_get(body, "temperature"), *top_p = json_object_get(body, "top_p");
    if (temp && !json_is_null(temp) && (!json_is_number(temp) || json_number_value(temp) < 0 ||
            json_number_value(temp) > 2 || json_object_set(config, "temperature", temp))) goto done;
    if (top_p && !json_is_null(top_p) && (!json_is_number(top_p) || json_number_value(top_p) < 0 ||
            json_number_value(top_p) > 1 || json_object_set(config, "topP", top_p))) goto done;
    json_t *tokens = json_object_get(body, "max_completion_tokens");
    if (!tokens || json_is_null(tokens)) tokens = json_object_get(body, "max_tokens");
    if (tokens && !json_is_null(tokens) && (!json_is_integer(tokens) || json_integer_value(tokens) <= 0 ||
            json_integer_value(tokens) > INT_MAX || json_object_set(config, "maxOutputTokens", tokens))) goto done;
    json_t *stop = json_object_get(body, "stop");
    if (nonempty(stop)) {
        if (json_object_set_new(config, "stopSequences", json_pack("[O]", stop))) goto done;
    } else if (json_is_array(stop)) {
        size_t i;
        json_t *item;
        if (json_array_size(stop) > 5) goto done;
        json_array_foreach(stop, i, item) if (!nonempty(item)) goto done;
        if (json_array_size(stop) && json_object_set(config, "stopSequences", stop)) goto done;
    } else if (stop && !json_is_null(stop)) goto done;
    if (json_object_size(config) && json_object_set(request, "generationConfig", config)) goto done;
    status = 0;
 done:
    json_decref(config);
    return status;
}

json_t *provider_gemini_request(json_t *body, json_t *entry) {
    (void)entry;
    size_t remaining = GPT_LIMIT;
    if (!json_is_object(body) || validate_json(body, 0, &remaining)) return NULL;
    json_t *request = json_object();
    if (!request || set_contents(request, json_object_get(body, "messages")) ||
        set_tools(request, json_object_get(body, "tools"), json_object_get(body, "tool_choice")) ||
        set_generation(request, body)) {
        json_decref(request);
        return NULL;
    }
    if (json_is_true(json_object_get(body, "term_native_search"))) {
        json_t *tools = json_object_get(request, "tools");
        json_t *options = json_object_get(request, "toolConfig");
        int failed = tools ? json_array_insert_new(tools, 0, json_pack("{s:{}}", "googleSearch")) :
            json_object_set_new(request, "tools", json_pack("[{s:{}}]", "googleSearch"));
        if (failed || (options && json_object_set_new(options, "includeServerSideToolInvocations", json_true()))) {
            json_decref(request);
            return NULL;
        }
    }
    // Gemini selects the model and SSE framing from the endpoint, not the body.
    return request;
}
