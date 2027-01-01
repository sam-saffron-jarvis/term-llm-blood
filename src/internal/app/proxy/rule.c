#include "internal/app/proxy/relay.h"
int proxy_rule(const char *s) {
    char method[8], prefix[1025];
    const char *space = s ? strchr(s, ' ') : NULL;
    if (!space || space - s > 6)
        return 0;
    memcpy(method, s, space - s);
    method[space - s] = 0;
    if (!proxy_method(method))
        return 0;
    const char *rule = space + 1;
    if (*rule == '=')
        return proxy_path(rule + 1);
    size_t n = strlen(rule);
    if (n < 3 || n - 2 >= sizeof prefix || strcmp(rule + n - 2, "/*"))
        return 0;
    memcpy(prefix, rule, n - 2);
    prefix[n - 2] = 0;
    return proxy_path(prefix);
}
const char *proxy_relay_verb(int method) {
    switch (method) {
    case EVHTTP_REQ_GET:
        return "GET";
    case EVHTTP_REQ_POST:
        return "POST";
    case EVHTTP_REQ_PUT:
        return "PUT";
    case EVHTTP_REQ_HEAD:
        return "HEAD";
    case EVHTTP_REQ_PATCH:
        return "PATCH";
    case EVHTTP_REQ_DELETE:
        return "DELETE";
    default:
        return "";
    }
}
