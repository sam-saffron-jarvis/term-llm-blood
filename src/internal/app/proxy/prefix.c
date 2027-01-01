#include "internal/app/proxy/proxy.h"

int proxy_prefix(const char *s) {
    if (!s || s[0] != '/')
        return 0;

    size_t len = strlen(s);
    if (len < 3 || s[len - 1] != '/' || strcmp(s, "/_proxy/") == 0 || strcmp(s, "/healthz/") == 0)
        return 0;

    char *mount = malloc(len - 1);
    if (!mount)
        return 0;

    memcpy(mount, s + 1, len - 2);
    mount[len - 2] = '\0';
    int valid = proxy_name(mount);
    free(mount);
    return valid;
}
