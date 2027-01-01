#include "internal/llm/factory/provider.h"

#include <openssl/rand.h>
#include <stdio.h>

// The transport supplies only its turn-local cache key. No local Grok account
// state, provider configuration or credentials are inputs to this codec.
extern const char *grok_session_id(void);

static const char *string(json_t *value) {
    const char *s = json_string_value(value);
    return s && !memchr(s, 0, json_string_length(value)) ? s : NULL;
}

static bool is_string(json_t *value, const char *expected) {
    const char *s = string(value);
    return s && !strcmp(s, expected);
}

static bool visible_session(const char *s) {
    if (!s || !*s || strlen(s) > 256) return false;
    for (; *s; ++s) if ((unsigned char)*s < 0x21 || (unsigned char)*s > 0x7e) return false;
    return true;
}

// Blood has selected the envelope and projected the shared Responses input.
// Bind the generated private session here, never in user-visible messages.
json_t *grok_request(json_t *body) {
    const char *session = grok_session_id();
    if (!visible_session(session) || !json_is_true(json_object_get(body,"stream")) ||
        !json_is_false(json_object_get(body,"store")) || !json_array_size(json_object_get(body,"input")) ||
        json_object_set_new(body, "prompt_cache_key", json_string(session))) return NULL;
    json_t *tools = json_object_get(body, "tools"), *tool;
    json_t *choice = json_object_get(body, "tool_choice");
    const char *forced = string(json_object_get(choice, "name"));
    size_t i;
    json_array_foreach(tools, i, tool) {
        if (!json_is_object(json_object_get(tool,"parameters"))) return NULL;
        if (forced && is_string(json_object_get(tool,"name"),forced)) forced = NULL;
        if (json_is_false(json_object_get(tool, "strict"))) json_object_del(tool, "strict");
        if (is_string(json_object_get(tool, "description"), "")) json_object_del(tool, "description");
    }
    return forced ? NULL : json_incref(body);
}

static int append_header(struct curl_slist **out, const char *line) {
    struct curl_slist *next = curl_slist_append(*out, line);
    if (!next) return -1;
    *out = next;
    return 0;
}

static int value_header(struct curl_slist **out, const char *name, const char *value) {
    char line[320];
    int n = snprintf(line, sizeof line, "%s: %s", name, value);
    return n < 0 || (size_t)n >= sizeof line ? -1 : append_header(out, line);
}

int grok_headers(const json_t *request, struct curl_slist **out) {
    const char *model = string(json_object_get(request, "model"));
    if (!model || !provider_valid_model(model) || !out) return -1;
    unsigned char id[16];
    if (RAND_bytes(id, sizeof id) != 1) return -1;
    id[6] = (id[6] & 0x0f) | 0x40;
    id[8] = (id[8] & 0x3f) | 0x80;
    char uuid[37];
    static const char hex[] = "0123456789abcdef";
    size_t pos = 0;
    for (size_t i = 0; i < sizeof id; ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10) uuid[pos++] = '-';
        uuid[pos++] = hex[id[i] >> 4];
        uuid[pos++] = hex[id[i] & 15];
    }
    uuid[pos] = 0;
    const char *session = string(json_object_get(request, "prompt_cache_key"));
    if (append_header(out, "X-XAI-Token-Auth: xai-grok-cli") ||
        append_header(out, "X-AuthenticateResponse: authenticate-response") ||
        append_header(out, "X-Grok-Client-Mode: headless") ||
        append_header(out, "X-Grok-Client-Version: 1.0.13") ||
        append_header(out, "X-Grok-Client-Identifier: term-llm") ||
        append_header(out, "User-Agent: term-llm") ||
        value_header(out, "X-Grok-Model-Override", model) ||
        value_header(out, "X-Grok-Req-Id", uuid)) return -1;
    if (session && (!visible_session(session) || value_header(out, "X-Grok-Conv-Id", session) ||
                    value_header(out, "X-Grok-Session-Id", session))) return -1;
    return 0;
}
