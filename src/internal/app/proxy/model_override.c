#include "internal/app/proxy/relay.h"
#include <stdlib.h>
#include <string.h>

#define PROXY_OVERRIDE_MAX ((size_t)64 << 20)

static int whitespace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r'; }

/* These scanners run only after validating the whole JSON document. */
static const char *string_end(const char *p) {
    for (++p; *p != '"'; ++p) {
        if (*p == '\\')
            ++p;
    }
    return p + 1;
}

static int model_key(const char *p, const char *end) {
    static const char name[] = "model";
    static const char hex[] = "0123456789abcdef";
    ++p;
    --end;
    for (size_t i = 0; i < sizeof(name) - 1; ++i) {
        if (p == end)
            return 0;
        if (*p == name[i]) {
            ++p;
        } else if (end - p >= 6 && !memcmp(p, "\\u006", 5) && (p[5] | 32) == hex[name[i] & 15]) {
            p += 6;
        } else {
            return 0;
        }
    }
    return p == end;
}

static const char *value_end(const char *p) {
    if (*p == '"')
        return string_end(p);
    if (*p == '{' || *p == '[') {
        size_t depth = 0;
        do {
            if (*p == '"') {
                p = string_end(p);
                continue;
            }
            if (*p == '{' || *p == '[')
                ++depth;
            if (*p == '}' || *p == ']')
                --depth;
            ++p;
        } while (depth);
        return p;
    }
    while (!whitespace(*p) && *p != ',' && *p != '}')
        ++p;
    return p;
}

int proxy_model_override(const char *model, const char *body, size_t n, char **out) {
    static const char member[] = "\"model\":";
    const size_t flags = JSON_ENCODE_ANY | JSON_COMPACT;
    if (!out)
        return 500;
    *out = NULL;
    if (!model || !*model)
        return 0;
    if (!body || !n || n > PROXY_OVERRIDE_MAX || memchr(body, '\0', n))
        return 400;

    json_error_t error;
    json_t *root = json_loadb(body, n, JSON_REJECT_DUPLICATES | JSON_ALLOW_NUL, &error);
    if (!root)
        return json_error_code(&error) == json_error_out_of_memory ? 500 : 400;
    int object = json_is_object(root);
    json_decref(root);
    if (!object)
        return 400;

    const char *open = body;
    while (whitespace(*open))
        ++open;
    ++open;
    const char *p = open;
    while (whitespace(*p))
        ++p;
    int has_members = *p != '}';
    const char *start = open, *end = open;
    int found = 0;
    while (*p != '}') {
        const char *key = p;
        const char *key_end = string_end(key);
        p = key_end;
        while (whitespace(*p))
            ++p;
        ++p; /* Colon. */
        while (whitespace(*p))
            ++p;
        const char *after = value_end(p);
        if (model_key(key, key_end)) {
            start = p;
            end = after;
            found = 1;
            break;
        }
        p = after;
        while (whitespace(*p))
            ++p;
        if (*p == '}')
            break;
        ++p; /* Comma. */
        while (whitespace(*p))
            ++p;
    }

    size_t model_n = 0;
    while (model_n < PROXY_OVERRIDE_MAX && model[model_n])
        ++model_n;
    if (model_n == PROXY_OVERRIDE_MAX)
        return 400;
    json_t *string = json_stringn(model, model_n);
    if (!string)
        return 500;
    size_t quoted = json_dumpb(string, NULL, 0, flags);
    size_t kept = n - (size_t)(end - start);
    size_t extra = found ? 0 : sizeof(member) - 1 + has_members;
    if (!quoted || extra > PROXY_OVERRIDE_MAX - kept || quoted > PROXY_OVERRIDE_MAX - kept - extra) {
        json_decref(string);
        return quoted ? 400 : 500;
    }

    char *result = malloc(kept + extra + quoted + 1);
    if (!result) {
        json_decref(string);
        return 500;
    }
    size_t prefix = (size_t)(start - body);
    memcpy(result, body, prefix);
    char *dest = result + prefix;
    if (!found) {
        memcpy(dest, member, sizeof(member) - 1);
        dest += sizeof(member) - 1;
    }
    size_t written = json_dumpb(string, dest, quoted, flags);
    json_decref(string);
    if (written != quoted) {
        free(result);
        return 500;
    }
    dest += quoted;
    if (!found && has_members)
        *dest++ = ',';
    size_t suffix = n - (size_t)(end - body);
    memcpy(dest, end, suffix);
    dest[suffix] = '\0';
    *out = result;
    return 0;
}
