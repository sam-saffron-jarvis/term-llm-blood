#include "internal/llm/factory/provider.h"
#include <arpa/inet.h>
#include <strings.h>

int acp_trust(const char *pem, const char *const *hosts, int count);

static const char *text(json_t *v, size_t max) {
    const char *s = json_string_value(v);
    size_t n = json_string_length(v);
    return s && n && n <= max && !memchr(s, '\0', n) ? s : NULL;
}

static int exact_hosts(json_t *list, const char *const *hosts, size_t count) {
    if (json_array_size(list) != count)
        return 0;
    unsigned seen = 0;
    for (size_t i = 0; i < count; ++i) {
        const char *host = text(json_array_get(list, i), 253);
        if (!host)
            return 0;
        size_t j = 0;
        while (j < count && strcmp(host, hosts[j]))
            ++j;
        if (j == count || (seen & (1u << j)))
            return 0;
        seen |= 1u << j;
    }
    return 1;
}

/* Match the raw authority for HTTP; curl can normalize ambiguous IPv4 spellings. */
static int loopback(const char *authority) {
    int v6 = *authority == '[';
    const char *host = authority + v6;
    const char *end = v6 ? strchr(host, ']') : host + strcspn(host, ":");
    char ip[INET6_ADDRSTRLEN];
    if (!end || end == host || (size_t)(end - host) >= sizeof ip)
        return 0;
    size_t n = (size_t)(end - host);
    memcpy(ip, host, n);
    ip[n] = '\0';
    if (v6) {
        struct in6_addr a;
        return inet_pton(AF_INET6, ip, &a) == 1 &&
               (IN6_IS_ADDR_LOOPBACK(&a) || (IN6_IS_ADDR_V4MAPPED(&a) && a.s6_addr[12] == 127));
    }
    struct in_addr a;
    return !strcasecmp(ip, "localhost") ||
           (inet_pton(AF_INET, ip, &a) == 1 && (ntohl(a.s_addr) >> 24) == 127);
}

static int valid_origin(const char *url) {
    int plain = !strncasecmp(url, "http://", 7);
    if (!plain && strncasecmp(url, "https://", 8))
        return 0;
    const char *authority = url + (plain ? 7 : 8);
    if (!*authority || authority[strlen(authority) - 1] == ':')
        return 0;
    for (const unsigned char *p = (const unsigned char *)authority; *p; ++p)
        if (*p <= ' ' || *p >= 0x7f || strchr("/?#@\\%", *p))
            return 0;
    if (plain && !loopback(authority))
        return 0;

    CURLU *u = curl_url();
    if (!u)
        return 0;
    char *port = NULL;
    int ok = !curl_url_set(u, CURLUPART_URL, url, CURLU_DISALLOW_USER) &&
             !curl_url_get(u, CURLUPART_PORT, &port, CURLU_DEFAULT_PORT) && strcmp(port, "0");
    curl_free(port);
    curl_url_cleanup(u);
    return ok;
}

/* The caller supplies the authorized origin and decodes with JSON_REJECT_DUPLICATES.
 * Ignore unrelated fields: this validator does not handle identity or credentials. */
int native_proxy_meta(json_t *doc, const char *origin, const char *const *hosts, int count) {
    if (!origin || !json_is_object(doc))
        return 0;
    json_t *version = json_object_get(doc, "protocol_version");
    if (!json_is_integer(version) || json_integer_value(version) != 2)
        return 0;
    const char *mode = text(json_object_get(doc, "token_mode"), 5);
    const char *route = text(json_object_get(doc, "route"), 64);
    const char *url = text(json_object_get(doc, "proxy_url"), 8192);
    const char *pem = text(json_object_get(doc, "certificate_pem"), 32 * 1024);
    if (!mode || strcmp(mode, "vault") || !provider_valid_name(route) ||
        !exact_hosts(json_object_get(doc, "hosts"), hosts, (size_t)count) || !url || strcmp(url, origin) ||
        !valid_origin(url) || !pem)
        return 0;
    return acp_trust(pem, hosts, count) == 1;
}

int acp_meta(json_t *doc, const char *origin) {
    static const char *const hosts[] = {"oauth2.googleapis.com", "www.googleapis.com",
                                        "daily-cloudcode-pa.googleapis.com"};
    return native_proxy_meta(doc, origin, hosts, 3);
}
