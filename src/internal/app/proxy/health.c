#include "internal/app/proxy/proxy.h"
#include <curl/curl.h>

static size_t discard_body(char *data, size_t size, size_t count, void *context) {
    (void)data;
    (void)context;
    return size * count;
}

int proxy_health(int port) {
    if (port < 1 || port > 65535)
        return 0;

    char url[sizeof("http://127.0.0.1:65535/healthz")];
    snprintf(url, sizeof(url), "http://127.0.0.1:%d/healthz", port);

    CURL *curl = curl_easy_init();
    if (!curl)
        return 0;

    long status = 0;
    int ok = curl_easy_setopt(curl, CURLOPT_URL, url) == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L) == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_TIMEOUT, 2L) == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L) == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 0L) == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_PROXY, "") == CURLE_OK &&
             curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, discard_body) == CURLE_OK &&
             curl_easy_perform(curl) == CURLE_OK &&
             curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status) == CURLE_OK && status == 200;

    curl_easy_cleanup(curl);
    return ok;
}
