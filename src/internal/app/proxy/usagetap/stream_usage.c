#include "internal/app/proxy/relay.h"
#include <stdlib.h>
#include <string.h>

#define SSE_MAX (4u << 20)

static int space(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r'; }

static void trim(const char **s, size_t *n) {
    while (*n && space(**s)) {
        ++*s;
        --*n;
    }
    while (*n && space((*s)[*n - 1]))
        --*n;
}

static int hex(char c) {
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

/* Look only at object-valued usage keys, not string contents or usage:null. */
static int may_have_usage(const char *s, size_t n) {
    unsigned depth = 0;
    for (size_t i = 0; i < n;) {
        char c = s[i++];
        if (c == '{' || c == '[')
            ++depth;
        if ((c == '}' || c == ']') && depth)
            --depth;
        if (c != '"')
            continue;
        char key[sizeof("usageMetadata") - 1];
        size_t used = 0;
        while (i < n && s[i] != '"') {
            c = s[i++];
            if (c == '\\' && i < n) {
                c = s[i++];
                if (c == 'u' && n - i >= 4 && s[i] == '0' && s[i + 1] == '0') {
                    int hi = hex(s[i + 2]), lo = hex(s[i + 3]);
                    c = hi >= 0 && lo >= 0 ? (char)(16 * hi + lo) : 0;
                    i += 4;
                } else {
                    c = 0;
                }
            }
            if (used < sizeof(key))
                key[used] = c;
            if (used <= sizeof(key))
                ++used;
        }
        if (i == n)
            break;
        ++i;
        if (depth < 1 || depth > 2 ||
            !((used == 5 && !memcmp(key, "usage", 5)) ||
              (used == sizeof(key) && !memcmp(key, "usageMetadata", sizeof(key)))))
            continue;
        size_t j = i;
        while (j < n && space(s[j]))
            ++j;
        if (j == n || s[j++] != ':')
            continue;
        while (j < n && space(s[j]))
            ++j;
        if (j < n && s[j] == '{')
            return 1;
    }
    return 0;
}

static int changed(json_t *acc, const char *key, json_t *next) {
    return next && !json_equal(json_object_get(acc, key), next);
}

/* Anthropic counters are cumulative. Missing fields in a delta keep their
 * previous values; breakdowns cannot outlive a change to their total. */
static json_t *anthropic(json_t *body, json_t *envelope, int start) {
    json_t *next = json_object_get(body, "usage");
    if (!json_is_object(next))
        return NULL;
    json_t *acc = json_object_get(envelope, "usage");
    if (start)
        json_object_clear(acc);

    json_t *output = json_object_get(next, "output_tokens");
    json_t *details = json_object_get(next, "output_tokens_details");
    if (json_object_get(details, "thinking_tokens")) {
        if (json_object_set(acc, "output_tokens_details", details))
            return NULL;
    } else if (changed(acc, "output_tokens", output) ||
               (details && !json_is_null(details) && !json_is_object(details))) {
        json_object_del(acc, "output_tokens_details");
    }

    json_t *writes = json_object_get(next, "cache_creation_input_tokens");
    json_t *split = json_object_get(next, "cache_creation");
    if (split && !json_is_null(split)) {
        if (json_object_set(acc, "cache_creation", split))
            return NULL;
    } else if (changed(acc, "cache_creation_input_tokens", writes)) {
        json_object_del(acc, "cache_creation");
    }

    static const char *const keys[] = {"input_tokens", "output_tokens", "cache_read_input_tokens",
                                       "cache_creation_input_tokens"};
    for (size_t i = 0; i < sizeof(keys) / sizeof(*keys); ++i) {
        json_t *value = json_object_get(next, keys[i]);
        if (value && json_object_set(acc, keys[i], value))
            return NULL;
    }
    return proxy_anthropic_usage(envelope);
}

static int terminal(const char *type) {
    return !strcmp(type, "response.completed") || !strcmp(type, "response.incomplete") ||
           !strcmp(type, "response.failed") || !strcmp(type, "response.done");
}

static void dispatch(const char *s, size_t n, json_t **usage, json_t **message) {
    trim(&s, &n);
    if (!n || *s != '{' || !may_have_usage(s, n))
        return;
    json_t *event = json_loadb(s, n, JSON_REJECT_DUPLICATES, NULL);
    if (!event)
        return;
    const char *type = js_text(event, "type");
    json_t *response = json_object_get(event, "response");
    json_t *found = NULL;
    int merged = 0;
    if (terminal(type)) {
        found = pr_usage(event);
    } else if (!strcmp(type, "message_start") || !strcmp(type, "message_delta")) {
        int start = !strcmp(type, "message_start");
        json_t *body = start ? json_object_get(event, "message") : event;
        if (json_is_object(json_object_get(body, "usage"))) {
            if (!*message)
                *message = json_pack("{s:{}}", "usage");
            if (*message) {
                merged = 1;
                found = anthropic(body, *message, start);
            }
        }
    } else if (!*type) {
        const char *object = js_text(event, "object");
        if (json_is_object(json_object_get(event, "usageMetadata")))
            found = proxy_gemini_usage(event);
        else if (json_is_object(json_object_get(response, "usageMetadata")))
            found = proxy_gemini_usage(response);
        else if (!*object || !strcmp(object, "chat.completion.chunk") ||
                 !strcmp(object, "chat.completion") || !strcmp(object, "text_completion") ||
                 !strcmp(object, "response"))
            found = pr_usage(event);
    }
    json_decref(event);
    if (found || merged) {
        json_decref(*usage);
        *usage = found;
    }
}

json_t *proxy_stream_usage(const char *data, size_t len) {
    if (!data || !len || len > SSE_MAX)
        return NULL;
    size_t pos = 0, used = 0;
    if (len >= 3 && !memcmp(data, "\xef\xbb\xbf", 3))
        pos = 3;
    char *joined = NULL;
    const char *payload = NULL;
    json_t *usage = NULL, *message = NULL;
    while (pos < len) {
        size_t start = pos;
        while (pos < len && data[pos] != '\n' && data[pos] != '\r')
            ++pos;
        size_t n = pos - start;
        if (pos < len && data[pos++] == '\r' && pos < len && data[pos] == '\n')
            ++pos;
        if (!n) {
            if (payload)
                dispatch(payload, used, &usage, &message);
            payload = NULL;
            used = 0;
            continue;
        }
        if (n < 5 || memcmp(data + start, "data:", 5))
            continue;
        const char *line = data + start + 5;
        n -= 5;
        if (n && *line == ' ') {
            ++line;
            --n;
        }
        const char *value = line;
        size_t value_len = n;
        trim(&value, &value_len);
        if (value_len == 6 && !memcmp(value, "[DONE]", 6))
            break;
        if (!payload) {
            payload = line;
            used = n;
            continue;
        }
        if (!joined)
            joined = malloc(len);
        if (!joined)
            break;
        if (payload != joined)
            memcpy(joined, payload, used);
        /* Joined values occupy no more than their original wire span. */
        joined[used++] = '\n';
        memcpy(joined + used, line, n);
        used += n;
        payload = joined;
    }
    if (pos == len && payload)
        dispatch(payload, used, &usage, &message);
    json_decref(message);
    free(joined);
    return usage;
}
