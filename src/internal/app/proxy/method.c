#include "internal/app/proxy/relay.h"
#include "internal/app/proxy/proxy.h"
#include <string.h>

int proxy_method(const char *s) {
    if (!s)
        return 0;
    if (strcmp(s, "GET") == 0)
        return EVHTTP_REQ_GET;
    if (strcmp(s, "POST") == 0)
        return EVHTTP_REQ_POST;
    if (strcmp(s, "PUT") == 0)
        return EVHTTP_REQ_PUT;
    if (strcmp(s, "PATCH") == 0)
        return EVHTTP_REQ_PATCH;
    if (strcmp(s, "DELETE") == 0)
        return EVHTTP_REQ_DELETE;
    if (strcmp(s, "HEAD") == 0)
        return EVHTTP_REQ_HEAD;
    return 0;
}

int proxy_rule_matches(const char *rule, const char *method, const char *path) {
    if (!rule || !proxy_method(method) || !proxy_path(path))
        return 0;

    size_t method_len = strlen(method);
    if (strncmp(rule, method, method_len) != 0 || rule[method_len] != ' ')
        return 0;

    const char *pattern = rule + method_len + 1;
    if (*pattern == '=')
        return strcmp(pattern + 1, path) == 0;

    size_t len = strlen(pattern);
    char prefix[1025]; /* proxy_path accepts at most 1024 bytes. */
    if (len < 3 || len - 2 >= sizeof(prefix) || pattern[len - 2] != '/' || pattern[len - 1] != '*')
        return 0;

    size_t base_len = len - 2;
    memcpy(prefix, pattern, base_len);
    prefix[base_len] = '\0';
    return proxy_path(prefix) && strncmp(path, pattern, base_len + 1) == 0;
}
