#include "internal/memory/memory.h"
#include <stdint.h>
#include <string.h>

static int duration_digit(char c) { return c >= '0' && c <= '9'; }

int mm_duration(const char *s, long long *seconds) {
    static const struct {
        const char *name;
        uint64_t ns;
    } units[] = {
        {"ns", 1},       {"us", 1000},      {"\xc2\xb5s", 1000},   {"\xce\xbcs", 1000},
        {"ms", 1000000}, {"s", 1000000000}, {"m", 60000000000ULL}, {"h", 3600000000000ULL},
    };
    const uint64_t max = INT64_MAX;
    uint64_t total = 0;

    if (!s || !seconds)
        return -1;
    if (*s == '+')
        ++s;
    if (strcmp(s, "0") == 0) {
        *seconds = 0;
        return 0;
    }
    if (!*s)
        return -1;

    while (*s) {
        uint64_t whole = 0, unit = 0, fraction = 0;
        const char *start = s;
        while (duration_digit(*s)) {
            unsigned digit = (unsigned)(*s++ - '0');
            if (whole > (max - digit) / 10)
                return -1;
            whole = whole * 10 + digit;
        }
        int has_whole = s != start;
        const char *frac = s, *end = s;
        if (*s == '.') {
            frac = ++s;
            while (duration_digit(*s))
                ++s;
            end = s;
        }
        if (!has_whole && frac == end)
            return -1;

        for (size_t i = 0; i < sizeof units / sizeof units[0]; ++i) {
            size_t len = strlen(units[i].name);
            if (strncmp(s, units[i].name, len) == 0) {
                unit = units[i].ns;
                s += len;
                break;
            }
        }
        if (!unit || whole > (max - total) / unit)
            return -1;
        total += whole * unit;

        /* Work right-to-left to truncate to nanoseconds without rounding
           errors or overflowing on arbitrarily long fractions. */
        while (end != frac)
            fraction = ((unsigned)(*--end - '0') * unit + fraction) / 10;
        if (fraction > max - total)
            return -1;
        total += fraction;
    }

    *seconds = (long long)(total / 1000000000);
    return 0;
}
