#include <string.h>

static int img_url_digit(char c) {
    return c >= '0' && c <= '9';
}

static int img_url_alnum(char c) {
    return img_url_digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

// Accept only ASCII DNS-style labels, without trailing dots or empty labels.
static int img_url_hostname(const char *p, const char *end) {
    if (p == end || end - p > 253) return 0;
    while (p < end) {
        const char *label = p;
        if (!img_url_alnum(*p)) return 0;
        do {
            ++p;
        } while (p < end && (img_url_alnum(*p) || *p == '-'));
        if (p - label > 63 || p[-1] == '-') return 0;
        if (p == end) return 1;
        if (*p++ != '.') return 0;
    }
    return 0;
}

// Validate without decoding or normalizing. The caller may strip one trailing
// slash after validation and must independently disable HTTP redirects.
int img_valid_root(const char *root) {
    int local = 0;
    const char *p;
    if (!root) return 0;
    if (strncmp(root, "https://", 8) == 0) {
        p = root + 8;
    } else if (strncmp(root, "http://", 7) == 0) {
        p = root + 7;
        local = 1;
    } else {
        return 0;
    }

    const char *host = p;
    p += strcspn(p, ":/");
    if (local) {
        if (p - host != 9 || memcmp(host, "127.0.0.1", 9) != 0 || *p != ':') return 0;
    } else if (!img_url_hostname(host, p)) {
        return 0;
    }

    if (*p == ':') {
        unsigned long port = 0;
        if (!img_url_digit(*++p)) return 0;
        do {
            port = port * 10 + (unsigned long)(*p++ - '0');
            if (port > 65535) return 0;
        } while (img_url_digit(*p));
        if (port == 0) return 0;
    }

    while (*p == '/') {
        const char *segment = ++p;
        if (!*p) return 1; // One optional trailing slash.
        // Unreserved bytes only: no escaping, delimiters or path parameters.
        while (img_url_alnum(*p) || *p == '-' || *p == '_' || *p == '.' || *p == '~') ++p;
        if (p == segment || (p - segment == 1 && segment[0] == '.') ||
            (p - segment == 2 && segment[0] == '.' && segment[1] == '.')) return 0;
    }
    return *p == '\0';
}
