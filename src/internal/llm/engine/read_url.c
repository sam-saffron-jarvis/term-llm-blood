#define _GNU_SOURCE
#include "internal/search/search.h"
#include "internal/codemode/code.h"
#include "internal/tools/local_tools.h"
#include <arpa/inet.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static bool blocked_ip(const struct sockaddr *addr) {
    const unsigned char *p;
    if (addr->sa_family == AF_INET6) {
        const struct in6_addr *v6 = &((const struct sockaddr_in6 *)addr)->sin6_addr;
        if (!IN6_IS_ADDR_V4MAPPED(v6)) {
            p = v6->s6_addr;
            return IN6_IS_ADDR_LOOPBACK(v6) || IN6_IS_ADDR_UNSPECIFIED(v6) ||
                IN6_IS_ADDR_LINKLOCAL(v6) || IN6_IS_ADDR_MULTICAST(v6) || (p[0] & 0xfe) == 0xfc;
        }
        p = v6->s6_addr + 12;
    } else if (addr->sa_family == AF_INET) {
        p = (const unsigned char *)&((const struct sockaddr_in *)addr)->sin_addr;
    } else return true;
    return p[0] == 0 || p[0] == 10 || p[0] == 127 || p[0] >= 224 ||
        (p[0] == 169 && p[1] == 254) || (p[0] == 172 && p[1] >= 16 && p[1] <= 31) ||
        (p[0] == 192 && p[1] == 168);
}

// Resolve every address before any request, and pin the selected address set
// for this hop. An explicit curl proxy still receives a normal HTTP/CONNECT
// request and is responsible for resolving the already validated target.
static bool pin_target(CURL *curl, CURLU *url, struct curl_slist **resolve, const char **err) {
    char *hostname = NULL, *port = NULL, *pin = NULL;
    struct addrinfo *addresses = NULL;
    bool ok = false;
    if (curl_url_get(url, CURLUPART_HOST, &hostname, 0) || !*hostname ||
        curl_url_get(url, CURLUPART_PORT, &port, CURLU_DEFAULT_PORT)) {
        *err = "url host is required";
        goto done;
    }
    char *host = hostname;
    size_t len = strlen(host);
    if (host[len - 1] == '.') host[--len] = 0;
    bool ipv6 = host[0] == '[' && len > 2 && host[len - 1] == ']';
    if (ipv6) { host[--len] = 0; ++host; --len; }
    if (!strcasecmp(host, "localhost") || (len >= 10 && !strcasecmp(host + len - 10, ".localhost")) ||
        !strcasecmp(host, "metadata.google.internal") || !strcasecmp(host, "metadata.goog")) {
        *err = "url host is not allowed";
        goto done;
    }
    struct addrinfo hints = {.ai_socktype=SOCK_STREAM, .ai_family=AF_UNSPEC};
    int code = getaddrinfo(host, port, &hints, &addresses);
    if (code || !addresses) {
        search_error(err, "resolve url host: %s", code ? gai_strerror(code) : "no IP addresses found");
        goto done;
    }
    for (struct addrinfo *a = addresses; a; a = a->ai_next) {
        if (blocked_ip(a->ai_addr)) { *err = "url host is not allowed"; goto done; }
    }
    if (!ipv6) {
        // Use the exact authority spelling needed for curl's DNS cache (a
        // trailing dot is significant there, even though not in the blocklist).
        curl_free(hostname);
        hostname = NULL;
        if (curl_url_get(url, CURLUPART_HOST, &hostname, 0) || asprintf(&pin, "%s:%s:", hostname, port) < 0)
            goto memory;
        bool first = true;
        for (struct addrinfo *a = addresses; a; a = a->ai_next) {
            char ip[INET6_ADDRSTRLEN];
            bool v6 = a->ai_family == AF_INET6;
            const void *value = v6 ? (const void *)&((const struct sockaddr_in6 *)a->ai_addr)->sin6_addr :
                                    (const void *)&((const struct sockaddr_in *)a->ai_addr)->sin_addr;
            if (!inet_ntop(a->ai_family, value, ip, sizeof(ip))) goto memory;
            char *next;
            if (asprintf(&next, "%s%s%s%s%s", pin, first ? "" : ",", v6 ? "[" : "", ip, v6 ? "]" : "") < 0)
                goto memory;
            free(pin);
            pin = next;
            first = false;
        }
        *resolve = curl_slist_append(NULL, pin);
        if (!*resolve || curl_easy_setopt(curl, CURLOPT_RESOLVE, *resolve)) goto memory;
    }
    ok = true;
    goto done;
memory:
    *err = "cannot pin resolved url host";
done:
    free(pin);
    if (addresses) freeaddrinfo(addresses);
    curl_free(hostname);
    curl_free(port);
    return ok;
}

static char *resolve_target(const char *raw, const char **err) {
    char *input = NULL, *result = NULL;
    CURLU *url = curl_url();
    if (!url || asprintf(&input, "%s%s", !strncasecmp(raw,"http://",7) || !strncasecmp(raw,"https://",8) ? "" : "https://", raw) < 0) {
        *err = "out of memory";
        goto done;
    }
    if (strchr(input,'\\') || curl_url_set(url, CURLUPART_URL, input, CURLU_DISALLOW_USER | CURLU_PATH_AS_IS)) {
        *err = "invalid url: expected an HTTP(S) URL without credentials";
        goto done;
    }
    for (int hop = 0; hop < 10; ++hop) {
        if (cm_local_stop()) { *err = "Code Mode tool scope expired"; goto done; }
        struct curl_slist *resolve = NULL;
        struct search_response response = {0};
        char *current = NULL, *scheme = NULL;
        CURL *curl = curl_easy_init();
        *err = "url scheme must be http or https";
        bool parsed = !curl_url_get(url, CURLUPART_SCHEME, &scheme, 0) &&
            (!strcmp(scheme,"http") || !strcmp(scheme,"https")) && !curl_url_get(url, CURLUPART_URL, &current, 0);
        if (curl && parsed && pin_target(curl, url, &resolve, err)) {
            CURLcode code = search_http(curl, current, NULL, NULL, 120, false, 0, 0, &response);
            if (code && !(code == CURLE_WRITE_ERROR && response.stopped)) {
                search_error(err,"check url redirects: %s",curl_easy_strerror(code));
            } else if (response.status < 300 || response.status >= 400) {
                result = strdup(hop == 0 ? input : current);
            } else {
                char *next = NULL;
                if (curl_easy_getinfo(curl, CURLINFO_REDIRECT_URL, &next) || !next || !*next)
                    *err = "redirect response missing location header";
                else if (curl_url_set(url, CURLUPART_URL, next, CURLU_DISALLOW_USER | CURLU_PATH_AS_IS))
                    *err = "invalid redirect location";
                else *err = NULL;
            }
        }
        curl_free(scheme);
        curl_free(current);
        curl_easy_cleanup(curl);
        curl_slist_free_all(resolve);
        free(response.body);
        if (result || *err) goto done;
    }
    *err = "too many redirects";
done:
    curl_url_cleanup(url);
    free(input);
    return result;
}

static const char *status_text(long status) {
    switch (status) {
        case 301: return "Moved Permanently";
        case 302: return "Found";
        case 307: return "Temporary Redirect";
        case 308: return "Permanent Redirect";
        case 400: return "Bad Request";
        case 401: return "Unauthorized";
        case 403: return "Forbidden";
        case 404: return "Not Found";
        case 429: return "Too Many Requests";
        case 500: return "Internal Server Error";
        case 502: return "Bad Gateway";
        case 503: return "Service Unavailable";
        case 504: return "Gateway Timeout";
        default: return "Unknown";
    }
}

char *tool_read_url(json_t *args, const char **err) {
    const char *raw = search_text(args,"url");
    if (!*raw) return search_error(err,"url is required");
    char *provider = search_setting(tool_config, NULL, "fetch_provider");
    if (!provider) return search_error(err,"Invalid search configuration");
    if (!strcmp(provider,"none")) { free(provider); return search_error(err,"Tool is not enabled"); }
    char *target = resolve_target(raw, err), *result = NULL;
    if (!target) goto done;
    if (!strcmp(provider,"exa_mcp")) {
        json_t *params = json_pack("{s:[s],s:i}","urls",target,"maxCharacters",SEARCH_READER_LIMIT);
        char *content = search_exa_mcp(tool_config,"web_fetch_exa",params,err);
        json_decref(params);
        if (content) { result = search_reader_text(content, strlen(content), false); free(content); }
        else if (asprintf(&result,"Error fetching URL: %s",*err) < 0) result = NULL;
        goto done;
    }
    char *reader = search_setting(tool_config, "jina", "base_url");
    char *root = search_root(reader,"https://r.jina.ai",err);
    free(reader);
    if (!root) {
        const char *reason = *err;
        char *detail = strdup(reason);
        search_error(err,"search.jina.base_url: %s", detail ? detail : "invalid endpoint");
        free(detail);
        goto done;
    }
    char *url;
    if (asprintf(&url,"%s/%s",root,target) >= 0) {
        CURL *curl = curl_easy_init();
        struct search_response response = {0};
        // The user-configured reader is trusted, but its redirect targets are
        // not. Do not let its response initiate another local network call.
        CURLcode code = search_http(curl,url,NULL,NULL,120,false,4*SEARCH_READER_LIMIT+4,0,&response);
        if (code && !response.stopped) {
            if (asprintf(&result,"Error fetching URL: %s",curl_easy_strerror(code)) < 0) result = NULL;
        } else if (response.status != 200) {
            if (asprintf(&result,"Error: HTTP %ld %s - Unable to fetch this URL.",response.status,status_text(response.status)) < 0) result = NULL;
        } else result = search_reader_text(response.body,response.size,response.stopped);
        free(response.body);
        curl_easy_cleanup(curl);
        free(url);
    }
    free(root);
done:
    free(target);
    free(provider);
    if (!result && !*err) *err = "cannot allocate reader result";
    return result;
}
