#include "internal/mcp/mcp.h"

#include <ctype.h>
#include <stdlib.h>
#include <string.h>

// Measure at most limit + 1 bytes, even for a very large environment value.
static size_t bounded_length(const char *value, size_t limit)
{
    size_t n = 0;
    while (n <= limit && value[n]) ++n;
    return n;
}

static bool name_start(char c)
{
    return c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool name_continue(char c)
{
    return name_start(c) || (c >= '0' && c <= '9');
}

static const char *append(char **out, size_t *len, size_t *capacity,
                          const char *data, size_t n)
{
    if (n > MP_CAP - *len) return "MCP expansion exceeds size limit";
    size_t need = *len + n + 1;
    if (need > *capacity) {
        size_t cap = *capacity ? *capacity : 64;
        while (cap < need) cap *= 2;
        if (cap > MP_CAP + 1) cap = MP_CAP + 1;
        char *next = realloc(*out, cap);
        if (!next) return "out of memory";
        *out = next;
        *capacity = cap;
    }
    memcpy(*out + *len, data, n);
    *len += n;
    (*out)[*len] = '\0';
    return NULL;
}

char *mp_expand(const char *value, const char **err)
{
    const char *problem = "invalid MCP expansion input";
    char *out = NULL;
    char *name = NULL;
    size_t len = 0, capacity = 0;
    if (!value) goto fail;
    size_t input_len = bounded_length(value, MP_CAP);
    if (input_len > MP_CAP) {
        problem = "MCP expansion exceeds size limit";
        goto fail;
    }
    const char *trimmed = value;
    while (isspace((unsigned char)*trimmed)) ++trimmed;
    if (!strncmp(trimmed, "op://", 5) || !strncmp(trimmed, "srv://", 6) ||
        !strncmp(trimmed, "file://", 7) || strstr(value, "$(")) {
        problem = "deferred MCP references are not supported";
        goto fail;
    }

    const char *p = value;
    for (;;) {
        const char *start = strstr(p, "${");
        const char *end = start ? strchr(start + 2, '}') : NULL;
        if (!end) {
            problem = append(&out, &len, &capacity, p, (size_t)(value + input_len - p));
            if (problem) goto fail;
            break;
        }
        const char *first = start + 2;
        const char *q = first;
        if (q < end && name_start(*q)) {
            do { ++q; } while (q < end && name_continue(*q));
        }
        if (q != first && end - q >= 2 && q[0] == ':' && q[1] == '-') {
            problem = "MCP environment defaults are not supported";
            goto fail;
        }
        if (q == first || q != end) {
            // Non-variable ${...} forms are literals, as in Go's overlay parser.
            problem = append(&out, &len, &capacity, p, (size_t)(end + 1 - p));
        } else {
            problem = append(&out, &len, &capacity, p, (size_t)(start - p));
            if (problem) goto fail;
            if (!name) {
                name = malloc(input_len + 1);
                if (!name) {
                    problem = "out of memory";
                    goto fail;
                }
            }
            size_t name_len = (size_t)(end - first);
            memcpy(name, first, name_len);
            name[name_len] = '\0';
            const char *replacement = getenv(name);
            if (!replacement) {
                problem = "MCP environment variable is not set";
                goto fail;
            }
            // Treat replacement bytes as data; do not expand them recursively.
            problem = append(&out, &len, &capacity, replacement,
                             bounded_length(replacement, MP_CAP - len));
        }
        if (problem) goto fail;
        p = end + 1;
    }
    free(name);
    if (err) *err = NULL;
    return out;

fail:
    free(name);
    free(out);
    if (err) *err = problem;
    return NULL;
}
