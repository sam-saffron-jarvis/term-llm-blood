#include <stddef.h>
#include <string.h>

static int tag_alnum(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
        (c >= '0' && c <= '9');
}

/* Match Go proxyprofile.TagCallerToken. On failure, leave token untouched. */
int delegated_tag_token(char *token, size_t cap, const char *tag) {
    static const char prefix[] = "sk-tlp-";
    enum { PREFIX_LEN = sizeof prefix - 1, TOKEN_LEN = PREFIX_LEN + 64, TAG_MAX = 64 };
    if (!token || !cap || !tag) return 0;
    if (!*tag) return 1;
    if (!tag_alnum((unsigned char)*tag)) return 0;
    size_t n = 1;
    for (; tag[n]; ++n) {
        unsigned char c = tag[n];
        if (n == TAG_MAX || !(tag_alnum(c) || c == '.' || c == '_' || c == '-')) return 0;
    }
    if (cap < TOKEN_LEN + 1 + n + 1) return 0;
    if (strncmp(token, prefix, PREFIX_LEN)) return 0;
    for (size_t i = PREFIX_LEN; i < TOKEN_LEN; ++i) {
        unsigned char c = token[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return 0;
    }
    if (token[TOKEN_LEN]) return 0;

    memmove(token + TOKEN_LEN + 1, tag, n + 1);
    token[TOKEN_LEN] = '.';
    return 1;
}
