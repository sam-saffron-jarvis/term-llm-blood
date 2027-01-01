#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "internal/app/serve/jobs/jobs.h"

/* The whitespace accepted by Go's strings.Fields. */
static int cron_space(const char *p) {
    unsigned char c = (unsigned char)*p;
    if (c == ' ' || (c >= '\t' && c <= '\r'))
        return 1;
    if (!strncmp(p, "\xc2\x85", 2) || !strncmp(p, "\xc2\xa0", 2))
        return 2;
    if (!strncmp(p, "\xe2\x80", 2)) {
        c = (unsigned char)p[2];
        if ((c >= 0x80 && c <= 0x8a) || c == 0xa8 || c == 0xa9 || c == 0xaf)
            return 3;
    }
    if (!strncmp(p, "\xe1\x9a\x80", 3) || !strncmp(p, "\xe2\x81\x9f", 3) ||
        !strncmp(p, "\xe3\x80\x80", 3))
        return 3;
    return 0;
}

static const char *cron_skip_space(const char *p) {
    int n;
    while ((n = cron_space(p)) != 0)
        p += n;
    return p;
}

static int cron_number(const char **pp, const char *end, int allow_minus, int64_t *value) {
    const char *p = *pp;
    int negative = p < end && allow_minus && *p == '-';
    if (p < end && (*p == '+' || negative))
        ++p;
    if (p == end || *p < '0' || *p > '9')
        return -1;
    int64_t n = 0;
    while (p < end && *p >= '0' && *p <= '9') {
        int digit = *p++ - '0';
        if (n > (INT64_MAX - digit) / 10)
            return -1;
        n = n * 10 + digit;
    }
    *pp = p;
    *value = negative ? -n : n;
    return 0;
}

static int cron_field(const char *p, const char *end, int min, int max, uint64_t *mask) {
    *mask = 0;
    if (end - p == 1 && *p == '*') {
        for (int i = min; i <= max; ++i)
            *mask |= UINT64_C(1) << i;
        return 0;
    }

    for (;;) {
        int64_t first = min, last = max, step = 1;
        if (end - p >= 2 && p[0] == '*' && p[1] == '/') {
            p += 2;
            if (cron_number(&p, end, 0, &step) || step == 0)
                return -1;
        } else {
            if (cron_number(&p, end, 0, &first))
                return -1;
            last = first;
            if (p < end && *p == '-') {
                ++p;
                if (cron_number(&p, end, 1, &last))
                    return -1;
            }
        }
        if (first < min || last > max || first > last)
            return -1;
        for (int64_t i = first;; i += step) {
            *mask |= UINT64_C(1) << i;
            if (step > last - i)
                break;
        }
        if (p == end)
            return 0;
        if (*p++ != ',' || p == end)
            return -1;
    }
}

int js_cron(const char *expr, const char *zone, time_t after, time_t *result) {
    static const int min[] = {0, 0, 1, 1, 0};
    static const int max[] = {59, 23, 31, 12, 6};
    uint64_t masks[5];
    if (!expr || !result)
        return -1;
    const char *p = cron_skip_space(expr);
    for (int i = 0; i < 5; ++i) {
        const char *start = p;
        while (*p && !cron_space(p))
            ++p;
        if (start == p || cron_field(start, p, min[i], max[i], &masks[i]))
            return -1;
        p = cron_skip_space(p);
    }
    if (*p)
        return -1;

    if (!zone)
        zone = "";
    if (!js_zone(zone))
        return -1;
    char tz[4096] = "UTC0";
    if (*zone && strcmp(zone, "UTC")) {
        /* Use the same zoneinfo tree as js_zone, independent of TZDIR. */
        int n = snprintf(tz, sizeof(tz), "/usr/share/zoneinfo/%s", zone);
        if (n < 0 || (size_t)n >= sizeof(tz))
            return -1;
    }

    /* Walk absolute minutes so DST gaps are skipped and folds occur twice. */
    int remainder = (int)(after % 60);
    if (remainder < 0)
        remainder += 60;
    time_t t;
    if (__builtin_add_overflow(after, 60 - remainder, &t))
        return -1;

    const char *old = getenv("TZ");
    char *saved = old ? strdup(old) : NULL;
    if (old && !saved)
        return -1;
    if (setenv("TZ", tz, 1)) {
        free(saved);
        return -1;
    }
    tzset();

    int found = 0;
    for (int i = 0; i <= 366 * 24 * 60; ++i) {
        struct tm local;
        if (!localtime_r(&t, &local))
            break;
        if ((masks[0] & (UINT64_C(1) << local.tm_min)) && (masks[1] & (UINT64_C(1) << local.tm_hour)) &&
            (masks[2] & (UINT64_C(1) << local.tm_mday)) &&
            (masks[3] & (UINT64_C(1) << (local.tm_mon + 1))) &&
            (masks[4] & (UINT64_C(1) << local.tm_wday))) {
            found = 1;
            break;
        }
        if (__builtin_add_overflow(t, 60, &t))
            break;
    }

    int restored = saved ? setenv("TZ", saved, 1) : unsetenv("TZ");
    free(saved);
    tzset();
    if (restored || !found)
        return -1;
    *result = t;
    return 0;
}
