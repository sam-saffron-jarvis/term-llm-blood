#ifndef _XOPEN_SOURCE
#define _XOPEN_SOURCE 700
#endif
#include "internal/app/serve/jobs/jobs.h"
#include <limits.h>
#include <sys/stat.h>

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
