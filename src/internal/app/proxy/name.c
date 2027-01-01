#include "internal/app/proxy/proxy.h"

static int ascii_alnum(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
}

int proxy_name(const char *s) {
    if (!s || !ascii_alnum((unsigned char)s[0]))
        return 0;

    for (size_t i = 1; s[i]; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (i >= 80)
            return 0;
        if (!ascii_alnum(c) && c != '-' && c != '_' && (c != '.' || s[i - 1] == '.'))
            return 0;
    }
    return 1;
}
