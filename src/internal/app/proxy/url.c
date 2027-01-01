#include "internal/app/proxy/proxy.h"
#include <curl/curl.h>
#include <curl/urlapi.h>

static int hostname(const char *host, size_t len) {
    if (len == 0 || len > 253)
        return 0;

    size_t label = 0;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = (unsigned char)host[i];
        if (c == '.') {
            if (!label || host[i - 1] == '-')
                return 0;
            label = 0;
        } else {
            if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  (c == '-' && label)))
                return 0;
            if (++label > 63)
                return 0;
        }
    }
    return label != 0 && host[len - 1] != '-';
}

int proxy_valid_url(const char *s, int insecure) {
    if (!s)
        return 0;

    const char *host;
    int http = 0;
    if (strncmp(s, "https://", 8) == 0) {
        host = s + 8;
    } else if (insecure && strncmp(s, "http://", 7) == 0) {
        host = s + 7;
        http = 1;
    } else {
        return 0;
    }

    /* Validate the original spelling before libcurl can normalize it. */
    size_t len = strcspn(host, ":/");
    if (!hostname(host, len))
        return 0;

    const char *rest = host + len;
    if (http && (*rest != ':' || len != 9 || memcmp(host, "127.0.0.1", 9) != 0))
        return 0;
    if (*rest == ':') {
        unsigned int port = 0;
        for (++rest; *rest >= '0' && *rest <= '9'; ++rest) {
            port = port * 10 + (unsigned int)(*rest - '0');
            if (port > 65535)
                return 0;
        }
        if (!port)
            return 0;
    }
    if (*rest && (*rest != '/' || !proxy_path(rest)))
        return 0;

    CURLU *url = curl_url();
    if (!url)
        return 0;
    char *parsed_host = NULL;
    int valid =
        curl_url_set(url, CURLUPART_URL, s, CURLU_PATH_AS_IS | CURLU_DISALLOW_USER) == CURLUE_OK &&
        curl_url_get(url, CURLUPART_HOST, &parsed_host, 0) == CURLUE_OK && strlen(parsed_host) == len &&
        memcmp(parsed_host, host, len) == 0;
    curl_free(parsed_host);
    curl_url_cleanup(url);
    return valid;
}
