#include "internal/app/proxy/proxy.h"

int proxy_path(const char *s) {
    if (!s || s[0] != '/')
        return 0;

    int has_non_dot = 0;
    for (size_t i = 1; i <= 1024; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (c == '\0')
            return has_non_dot;
        if (c == '/') {
            if (!has_non_dot)
                return 0;
            has_non_dot = 0;
        } else if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                   c == '-' || c == '_' || c == '~') {
            has_non_dot = 1;
        } else if (c != '.') {
            return 0;
        }
    }
    return 0;
}
