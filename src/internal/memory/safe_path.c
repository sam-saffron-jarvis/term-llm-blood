#include "internal/memory/memory.h"

/* Decode one UTF-8 code point; return -1 for malformed input. */
static int next_rune(const unsigned char **cursor) {
    const unsigned char *p = *cursor;
    int rune = *p++, count, min;
    if (rune < 0x80) {
        *cursor = p;
        return rune;
    }
    if (rune >= 0xc2 && rune <= 0xdf) {
        rune &= 0x1f;
        count = 1;
        min = 0x80;
    } else if (rune >= 0xe0 && rune <= 0xef) {
        rune &= 0x0f;
        count = 2;
        min = 0x800;
    } else if (rune >= 0xf0 && rune <= 0xf4) {
        rune &= 0x07;
        count = 3;
        min = 0x10000;
    } else {
        return -1;
    }
    while (count--) {
        if ((*p & 0xc0) != 0x80)
            return -1;
        rune = (rune << 6) | (*p++ & 0x3f);
    }
    if (rune < min || rune > 0x10ffff || (rune >= 0xd800 && rune <= 0xdfff))
        return -1;
    *cursor = p;
    return rune;
}

int mm_safe(const char *path) {
    static const char blocked[] = "credentials";
    const int plural_len = (int)sizeof blocked - 1;
    if (!path)
        return 0;

    const unsigned char *p = (const unsigned char *)path;
    for (;;) {
        const unsigned char *start = p;
        int matched = 0;
        while (*p && *p != '/') {
            int rune = next_rune(&p);
            if (rune < 0x20 || (rune >= 0x7f && rune <= 0x9f) || rune == '\\')
                return 0;
            if (rune >= 'A' && rune <= 'Z')
                rune += 'a' - 'A';
            else if (rune == 0x017f) /* Unicode simple fold: long s. */
                rune = 's';
            if (matched >= 0)
                matched = rune == blocked[matched] ? matched + 1 : -1;
        }
        if (p == start ||
            (start[0] == '.' && (p - start == 1 || (p - start == 2 && start[1] == '.'))) ||
            matched == plural_len - 1 || matched == plural_len)
            return 0;
        if (!*p)
            return 1;
        ++p;
    }
}
