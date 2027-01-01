#include "macos/compat.h"
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "internal/memory/memory.h"
#include <locale.h>
#include <stdint.h>
#include <stdlib.h>
#include <wctype.h>

typedef struct {
    const unsigned char *start, *end;
    uint64_t hash;
} QueryField;

static uint32_t query_rune(const unsigned char **p) {
    const unsigned char *s = *p;
    uint32_t c = *s;
    unsigned n;
    if (c < 0x80) {
        *p += c != 0;
        return c;
    }
    if (c >= 0xc2 && c <= 0xdf) {
        n = 1;
        c &= 0x1f;
    } else if (c >= 0xe0 && c <= 0xef) {
        n = 2;
        c &= 0x0f;
    } else if (c >= 0xf0 && c <= 0xf4) {
        n = 3;
        c &= 0x07;
    } else {
        goto invalid;
    }
    for (unsigned i = 1; i <= n; ++i) {
        if ((s[i] & 0xc0) != 0x80)
            goto invalid;
        c = (c << 6) | (s[i] & 0x3f);
    }
    if ((n == 2 && c < 0x800) || (n == 3 && c < 0x10000) || (c >= 0xd800 && c <= 0xdfff) ||
        c > 0x10ffff)
        goto invalid;
    *p += n + 1;
    return c;

invalid:
    // Keep malformed bytes distinct from valid Unicode and from each other.
    ++*p;
    return 0x110000 + s[0];
}

static int query_space(uint32_t c) {
    // Unicode White_Space, as used by strings.Fields.
    return c == ' ' || (c >= '\t' && c <= '\r') || c == 0x85 || c == 0xa0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200a) || c == 0x2028 || c == 0x2029 || c == 0x202f ||
           c == 0x205f || c == 0x3000;
}

static int query_field(const unsigned char **p, QueryField *f) {
    const unsigned char *s;
    do {
        s = *p;
        if (!*s)
            return 0;
    } while (query_space(query_rune(p)));
    f->start = s;
    do {
        f->end = *p;
    } while (**p && !query_space(query_rune(p)));
    return 1;
}

static uint32_t query_lower(uint32_t c, locale_t locale) {
    if (c < 0x80)
        return (c >= 'A' && c <= 'Z') ? c + ('a' - 'A') : c;
    return locale && c <= 0x10ffff ? (uint32_t)towlower_l((wint_t)c, locale) : c;
}

static int query_equal(QueryField a, QueryField b, locale_t locale) {
    while (a.start < a.end && b.start < b.end) {
        if (query_lower(query_rune(&a.start), locale) != query_lower(query_rune(&b.start), locale))
            return 0;
    }
    return a.start == a.end && b.start == b.end;
}

char *mm_query(const char *input) {
    if (!input)
        return NULL;
    const unsigned char *start = (const unsigned char *)input, *p = start;
    QueryField field;
    size_t count = 0, size = 1;
    while (query_field(&p, &field)) {
        size_t len = (size_t)(field.end - field.start);
        if (SIZE_MAX - size < 3 || len > (SIZE_MAX - size - 3) / 2)
            return NULL;
        size += 2 * len + 3; // Worst case: every byte is a quote, plus delimiters.
        ++count;
    }
    if (!count || count > SIZE_MAX / sizeof(QueryField) / 2)
        return NULL;

    size_t slots = count * 2;
    QueryField *seen = calloc(slots, sizeof(*seen));
    char *query = malloc(size);
    if (!seen || !query) {
        free(seen);
        free(query);
        return NULL;
    }
    locale_t locale = newlocale(LC_CTYPE_MASK, "C.UTF-8", (locale_t)0);
    if (!locale)
        locale = newlocale(LC_CTYPE_MASK, "C.utf8", (locale_t)0);

    p = start;
    char *out = query;
    while (query_field(&p, &field)) {
        uint64_t hash = UINT64_C(14695981039346656037);
        for (const unsigned char *s = field.start; s < field.end;)
            hash = (hash ^ query_lower(query_rune(&s), locale)) * UINT64_C(1099511628211);
        field.hash = hash;
        size_t slot = (size_t)(hash % slots);
        while (seen[slot].start &&
               (hash != seen[slot].hash || !query_equal(field, seen[slot], locale))) {
            if (++slot == slots)
                slot = 0;
        }
        if (seen[slot].start)
            continue;
        seen[slot] = field;

        // Escape the MATCH grammar, not SQL: callers bind this as a parameter.
        if (out != query)
            *out++ = ' ';
        *out++ = '"';
        for (const unsigned char *s = field.start; s < field.end; ++s) {
            if (*s == '"')
                *out++ = '"';
            *out++ = (char)*s;
        }
        *out++ = '"';
    }
    *out = '\0';
    if (locale)
        freelocale(locale);
    free(seen);
    return query;
}
