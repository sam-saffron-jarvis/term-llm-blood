#ifndef _GNU_SOURCE
#define _GNU_SOURCE /* tm_gmtoff */
#endif
#include "internal/app/serve/jobs/jobs.h"
#include <limits.h>
#include <sys/stat.h>

int64_t term_cron_next(const uint8_t *expr, size_t len, int64_t after); /* cron.blood */

static int inside_zoneinfo(const char *resolved, const char *root) {
#ifdef __APPLE__
    /* The system tree is itself a link to a versioned directory. */
    char tree[PATH_MAX];
    if (!realpath(root, tree))
        return 0;
    size_t len = strlen(tree);
    return strncmp(resolved, tree, len) == 0 && resolved[len] == '/';
#else
    return strncmp(resolved, root, strlen(root)) == 0;
#endif
}

int js_zone(const char *zone) {
    static const char root[] = "/usr/share/zoneinfo/";
    if (!zone)
        return 0;
    if (!*zone || strcmp(zone, "UTC") == 0)
        return 1;

    /* Only zone-name components, never absolute paths or dot segments. */
    int component = 0;
    for (const unsigned char *p = (const unsigned char *)zone; *p; ++p) {
        if (*p == '/') {
            if (!component)
                return 0;
            component = 0;
        } else if ((*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z') || (*p >= '0' && *p <= '9') ||
                   *p == '_' || *p == '-' || *p == '+') {
            component = 1;
        } else {
            return 0;
        }
    }
    if (!component || strcmp(zone, "localtime") == 0 || strcmp(zone, "posixrules") == 0 ||
        strncmp(zone, "posix/", 6) == 0 || strncmp(zone, "right/", 6) == 0)
        return 0;

    char path[4096];
    int len = snprintf(path, sizeof(path), "%s%s", root, zone);
    if (len < 0 || (size_t)len >= sizeof(path))
        return 0;

    /* Allow IANA aliases, but not links that escape the zoneinfo tree. */
    char *resolved = realpath(path, NULL);
    if (!resolved)
        return 0;
    struct stat st;
    FILE *file = NULL;
    if (inside_zoneinfo(resolved, root) && stat(resolved, &st) == 0 &&
        S_ISREG(st.st_mode))
        file = fopen(resolved, "rb");
    free(resolved);
    if (!file)
        return 0;

    /* Exclude metadata and other non-zone files. */
    char magic[4];
    int valid = fread(magic, 1, sizeof(magic), file) == sizeof(magic) &&
                memcmp(magic, "TZif", sizeof(magic)) == 0;
    fclose(file);
    return valid;
}

/* Seconds east of UTC in the zone js_cron selected. */
int64_t term_cron_zone_offset(int64_t at) {
    time_t t = (time_t)at;
    struct tm local;
    return localtime_r(&t, &local) ? (int64_t)local.tm_gmtoff : 0;
}

/* Blood has no named time zones, so select one in libc around the search. */
int js_cron(const char *expr, const char *zone, time_t after, time_t *result) {
    if (!expr || !result)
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

    const char *old = getenv("TZ");
    char *saved = old ? strdup(old) : NULL;
    if (old && !saved)
        return -1;
    if (setenv("TZ", tz, 1)) {
        free(saved);
        return -1;
    }
    tzset();
    int64_t next = term_cron_next((const uint8_t *)expr, strlen(expr), after);
    int restored = saved ? setenv("TZ", saved, 1) : unsetenv("TZ");
    free(saved);
    tzset();
    if (restored || next < 0)
        return -1;
    *result = (time_t)next;
    return 0;
}
