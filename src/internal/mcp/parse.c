#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/mcp/mcp.h"
#include <errno.h>
#include <fcntl.h>
#include <locale.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

static json_t *run_read(const char *path, size_t *budget, const char **err) {
    FILE *input = stdin;
    if (strcmp(path, "-") != 0) {
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        struct stat st;
        if (fd < 0 || fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) ||
            !(input = fdopen(fd, "rb"))) {
            if (fd >= 0) close(fd);
            *err = "Cannot open MCP argument file";
            return NULL;
        }
    }
    char *buf = malloc(*budget + 1);
    json_t *value = NULL;
    if (!buf) {
        *err = "Cannot allocate MCP argument value";
    } else {
        size_t n = fread(buf, 1, *budget + 1, input);
        if (n > *budget) {
            *err = "MCP argument input exceeds byte limit";
        } else if (ferror(input)) {
            *err = "Cannot read MCP argument input";
        } else {
            value = json_stringn(buf, n);
            if (value) *budget -= n;
            else *err = "Cannot store MCP argument input as UTF-8";
        }
    }
    free(buf);
    if (input != stdin) fclose(input);
    return value;
}

static bool run_digit(char c, bool hex) {
    return (c >= '0' && c <= '9') ||
        (hex && ((c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F')));
}

static bool run_digits(const char **p, bool hex) {
    bool any = false;
    while (run_digit(**p, hex)) {
        any = true;
        ++*p;
        if (**p == '_' && run_digit((*p)[1], hex)) ++*p;
    }
    return any;
}

// Go's ParseFloat accepts separators, decimal floats, and hexadecimal floats
// with a mandatory binary exponent. Validate before using libc's conversion.
static bool run_float_syntax(const char *s) {
    if (*s == '+' || *s == '-') ++s;
    bool hex = s[0] == '0' && (s[1] == 'x' || s[1] == 'X');
    if (hex) {
        s += 2;
        if (*s == '_' && run_digit(s[1], true)) ++s;
    }
    bool any = run_digits(&s, hex);
    if (*s == '.') {
        ++s;
        any = run_digits(&s, hex) || any;
    }
    if (!any) return false;
    if (hex ? (*s == 'p' || *s == 'P') : (*s == 'e' || *s == 'E')) {
        ++s;
        if (*s == '+' || *s == '-') ++s;
        if (!run_digits(&s, false)) return false;
    } else if (hex) {
        return false;
    }
    return *s == '\0';
}

static json_t *run_value(const char *s, size_t *budget, const char **err) {
    if (*s == '@') return run_read(s + 1, budget, err);
    if (strcmp(s, "true") == 0) return json_true();
    if (strcmp(s, "false") == 0) return json_false();
    if (strcmp(s, "null") == 0) return json_null();
    const char *p = s + (*s == '+' || *s == '-');
    if (run_digit(*p, false) && p[strspn(p, "0123456789")] == '\0') {
        errno = 0;
        long long n = strtoll(s, NULL, 10);
        if (!errno) return json_integer(n);
    }
    if (strcasecmp(s, "nan") == 0 || strcasecmp(p, "inf") == 0 ||
        strcasecmp(p, "infinity") == 0) {
        *err = "MCP argument number must be finite";
        return NULL;
    }
    if (run_float_syntax(s)) {
        locale_t locale = newlocale(LC_NUMERIC_MASK, "C", (locale_t)0);
        char *plain = malloc(strlen(s) + 1);
        if (!locale || !plain) {
            if (locale) freelocale(locale);
            free(plain);
            *err = "Cannot convert MCP argument number";
            return NULL;
        }
        char *dst = plain;
        for (p = s; *p; ++p) if (*p != '_') *dst++ = *p;
        *dst = '\0';
        double n = strtod_l(plain, NULL, locale);
        free(plain);
        freelocale(locale);
        // Go leaves overflow as a string, but accepts subnormal and zero results.
        if (isfinite(n)) return json_real(n);
    }
    return json_string(s);
}

json_t *mp_parse_run(json_t *args, const char **err) {
    *err = "Cannot allocate MCP tool arguments";
    json_t *calls = json_array();
    json_t *current = NULL;
    size_t budget = MP_CAP;
    if (!calls) return NULL;
    if (!json_is_array(args) || !json_array_size(args)) {
        *err = "MCP run requires a tool name";
        goto fail;
    }
    size_t i;
    json_t *arg;
    json_array_foreach(args, i, arg) {
        const char *text = json_string_value(arg);
        size_t len = json_string_length(arg);
        if (!text || memchr(text, '\0', len)) {
            *err = "Invalid MCP run argument";
            goto fail;
        }
        const char *eq = strchr(text, '=');
        if (*text == '{') {
            if (!current) {
                *err = "MCP JSON argument requires a preceding tool name";
                goto fail;
            }
            json_t *obj = json_loadb(text, len, JSON_ALLOW_NUL, NULL);
            if (!json_is_object(obj)) {
                json_decref(obj);
                *err = "Invalid MCP JSON object argument";
                goto fail;
            }
            if (json_object_set_new(current, "arguments", obj) < 0) goto fail;
        } else if (eq) {
            if (!current) {
                *err = "MCP key=value argument requires a preceding tool name";
                goto fail;
            }
            json_t *value = run_value(eq + 1, &budget, err);
            if (!value || json_object_setn_new(json_object_get(current, "arguments"),
                                               text, (size_t)(eq - text), value) < 0)
                goto fail;
        } else {
            if (!len) {
                *err = "MCP run requires a nonempty tool name";
                goto fail;
            }
            current = json_pack("{s:O,s:{}}", "name", arg, "arguments");
            if (!current || json_array_append_new(calls, current) < 0) goto fail;
        }
    }
    *err = NULL;
    return calls;

fail:
    json_decref(calls);
    return NULL;
}
