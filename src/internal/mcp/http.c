#include "internal/mcp/mcp.h"

#include <arpa/inet.h>
#include <curl/curl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

struct response {
    char *body, *session;
    size_t used, cap, scanned, line, event;
    int status;
    bool sse, take_session, in_headers, skip_lf;
    json_t *id, *reply;
    const char *error;
};

static bool loopback_ip(const char *host)
{
    struct in_addr v4;
    struct in6_addr v6;
    return (inet_pton(AF_INET, host, &v4) == 1 && (ntohl(v4.s_addr) >> 24) == 127) ||
           (inet_pton(AF_INET6, host, &v6) == 1 && IN6_IS_ADDR_LOOPBACK(&v6));
}

static bool loopback_host(const char *host)
{
    return !strcasecmp(host, "localhost") || !strcmp(host, "[::1]") || loopback_ip(host);
}

static int require_loopback(void *ctx, char *remote, char *local, int port, int local_port)
{
    (void)ctx;
    (void)local;
    (void)port;
    (void)local_port;
    return loopback_ip(remote) ? CURL_PREREQFUNC_OK : CURL_PREREQFUNC_ABORT;
}

static size_t receive_body(char *data, size_t size, size_t count, void *ctx)
{
    struct response *r = ctx;
    if (!size) return 0;
    if (count > (MP_CAP - r->used) / size) {
        r->error = "MCP HTTP response too large";
        return 0;
    }
    size_t n = size * count, need = r->used + n;
    if (!n) return 0;
    if (need > r->cap) {
        size_t cap = r->cap ? r->cap : 4096;
        while (cap < need) cap *= 2;
        if (cap > MP_CAP) cap = MP_CAP;
        char *body = realloc(r->body, cap);
        if (!body) {
            r->error = "Cannot allocate MCP HTTP response";
            return 0;
        }
        r->body = body;
        r->cap = cap;
    }
    memcpy(r->body + r->used, data, n);
    r->used = need;

    // A Streamable HTTP peer may not close immediately after the matching
    // reply. Decode complete events without waiting for EOF or scanning twice.
    if (r->sse && r->id && r->status >= 200 && r->status < 300 &&
        r->status != 202 && r->status != 204) {
        while (r->scanned < r->used) {
            size_t i = r->scanned++;
            char ch = r->body[i];
            if (r->skip_lf && ch == '\n') {
                r->skip_lf = false;
                r->line = r->scanned;
                if (r->event == i) r->event = r->scanned;
                continue;
            }
            r->skip_lf = ch == '\r';
            if (ch != '\n' && ch != '\r') continue;
            if (i == r->line) {
                if (r->event < r->line) {
                    const char *ignored = NULL;
                    json_t *match = mp_http_decode(r->body + r->event, r->scanned - r->event,
                                                   r->id, &ignored);
                    if (match) {
                        json_decref(match);
                        // Apply the same validation to earlier frames as at EOF.
                        r->reply = mp_http_decode(r->body, r->scanned, r->id, &r->error);
                        return 0; // deliberately stop the transfer on match or decode error
                    }
                }
                r->event = r->scanned;
            }
            r->line = r->scanned;
        }
    }
    return n;
}

static size_t receive_header(char *data, size_t size, size_t count, void *ctx)
{
    struct response *r = ctx;
    size_t n = size * count; // libcurl provides whole, bounded header lines.
    if (n >= 5 && !memcmp(data, "HTTP/", 5)) {
        const char *space = memchr(data, ' ', n);
        r->status = 0;
        if (space && data + n - space >= 4 && space[1] >= '0' && space[1] <= '9' &&
            space[2] >= '0' && space[2] <= '9' && space[3] >= '0' && space[3] <= '9')
            r->status = (space[1] - '0') * 100 + (space[2] - '0') * 10 + space[3] - '0';
        r->in_headers = true;
        r->sse = false;
        free(r->session);
        r->session = NULL;
        return n;
    }
    size_t len = n;
    while (len && (data[len - 1] == '\r' || data[len - 1] == '\n')) len--;
    if (!len) r->in_headers = false;
    if (!r->in_headers || r->status < 200 || r->status >= 300) return n;
    const char *sep = memchr(data, ':', len);
    if (!sep) return n;
    size_t key_len = (size_t)(sep - data);
    const char *value = sep + 1, *end = data + len;
    while (value < end && (*value == ' ' || *value == '\t')) value++;
    while (end > value && (end[-1] == ' ' || end[-1] == '\t')) end--;
    size_t vlen = (size_t)(end - value);
    if (key_len == 12 && !strncasecmp(data, "Content-Type", key_len)) {
        const char *param = memchr(value, ';', vlen);
        if (param) end = param;
        while (end > value && (end[-1] == ' ' || end[-1] == '\t')) end--;
        r->sse = end - value == 17 && !strncasecmp(value, "text/event-stream", 17);
    } else if (r->take_session && key_len == 14 && !strncasecmp(data, "Mcp-Session-Id", key_len)) {
        if (!vlen || r->session) goto invalid;
        for (size_t i = 0; i < vlen; i++)
            if ((unsigned char)value[i] < 0x21 || (unsigned char)value[i] > 0x7e) goto invalid;
        r->session = malloc(vlen + 1);
        if (!r->session) {
            r->error = "Cannot allocate MCP HTTP session";
            return 0;
        }
        memcpy(r->session, value, vlen);
        r->session[vlen] = 0;
    }
    return n;
invalid:
    r->error = "Invalid MCP HTTP session header";
    return 0;
}

static bool append(struct curl_slist **list, const char *line)
{
    struct curl_slist *next = curl_slist_append(*list, line);
    if (!next) return false;
    *list = next;
    return true;
}

static bool append_value(struct curl_slist **list, const char *key, const char *value)
{
    size_t klen = strlen(key), vlen = strlen(value);
    if (klen >= MP_CAP || vlen >= MP_CAP || klen + vlen + 3 > MP_CAP) return false;
    char *line = malloc(klen + vlen + 3);
    if (!line) return false;
    memcpy(line, key, klen);
    line[klen] = vlen ? ':' : ';'; // libcurl uses ';' to transmit an empty value.
    if (vlen) {
        line[klen + 1] = ' ';
        memcpy(line + klen + 2, value, vlen + 1);
    } else line[klen + 1] = 0;
    bool ok = append(list, line);
    free(line);
    return ok;
}

static bool valid_key(const char *key)
{
    static const char *const reserved[] = {
        "Accept", "Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version",
        "Host", "Content-Length", "Transfer-Encoding", "Expect", "Upgrade",
        "Connection", "Proxy-Authorization", "Proxy-Connection", "TE", "Trailer",
    };
    if (!*key) return false;
    for (const unsigned char *p = (const unsigned char *)key; *p; p++)
        if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
              (*p >= '0' && *p <= '9') || strchr("!#$%&'*+-.^_`|~", *p))) return false;
    for (size_t i = 0; i < sizeof(reserved) / sizeof(*reserved); i++)
        if (!strcasecmp(key, reserved[i])) return false;
    return true;
}

static bool valid_value(const char *value)
{
    for (const unsigned char *p = (const unsigned char *)value; *p; p++)
        if ((*p < 0x20 && *p != '\t') || *p == 0x7f) return false;
    return true;
}

static int cancel_http(void *unused, curl_off_t dt, curl_off_t dn, curl_off_t ut, curl_off_t un)
{
    (void)unused; (void)dt; (void)dn; (void)ut; (void)un;
    return mp_cancelled();
}

json_t *mp_http(Mp *s, json_t *request, uint64_t end, const char **err)
{
    json_t *reply = NULL;
    struct response r = {.id = json_object_get(request, "id")};
    const char *method = json_string_value(json_object_get(request, "method"));
    r.take_session = r.id && method && !strcmp(method, "initialize");
    CURL *curl = NULL;
    CURLU *url = NULL;
    struct curl_slist *headers = NULL;
    char *scheme = NULL, *host = NULL, *body = NULL;
    const char *error = "Cannot set up MCP HTTP request";
    json_t *endpoint_node = json_object_get(s->config, "url");
    const char *endpoint = json_string_value(endpoint_node);
    if (!(curl = curl_easy_init()) || !(url = curl_url())) goto done;
    error = "Invalid MCP HTTP endpoint";
    if (!endpoint || strlen(endpoint) != json_string_length(endpoint_node) ||
        (strncasecmp(endpoint, "https://", 8) && strncasecmp(endpoint, "http://", 7)) ||
        curl_url_set(url, CURLUPART_URL, endpoint, CURLU_DISALLOW_USER) != CURLUE_OK ||
        curl_url_get(url, CURLUPART_SCHEME, &scheme, 0) != CURLUE_OK ||
        curl_url_get(url, CURLUPART_HOST, &host, 0) != CURLUE_OK) goto done;
    bool plain = !strcmp(scheme, "http");
    if (plain && !loopback_host(host)) {
        error = "MCP HTTP requires HTTPS outside loopback";
        goto done;
    }
    if (!plain && strcmp(scheme, "https")) goto done;
    error = "Cannot prepare MCP HTTP request";
    if (!(body = json_dumps(request, JSON_COMPACT))) goto done;
    size_t len = strlen(body);
    if (len > MP_CAP) {
        error = "MCP HTTP request too large";
        goto done;
    }
    if (!append(&headers, "Content-Type: application/json") ||
        !append(&headers, "Accept: application/json, text/event-stream") ||
        !append(&headers, "Expect:") ||
        (s->session && !append_value(&headers, "Mcp-Session-Id", s->session)) ||
        (s->version[0] && !append_value(&headers, "Mcp-Protocol-Version", s->version))) goto done;
    json_t *configured = json_object_get(s->config, "headers");
    if (configured && !json_is_object(configured)) {
        error = "Invalid MCP HTTP headers";
        goto done;
    }
    const char *key;
    json_t *entry;
    size_t key_len;
    json_object_keylen_foreach(configured, key, key_len, entry) {
        error = "Invalid MCP HTTP header";
        const char *value = json_string_value(entry);
        if (strlen(key) != key_len || !valid_key(key) || !value ||
            strlen(value) != json_string_length(entry)) goto done;
        const char *ignored = NULL;
        char *expanded = mp_expand(value, &ignored);
        if (!expanded) goto done;
        bool ok = valid_value(expanded) && append_value(&headers, key, expanded);
        free(expanded);
        if (!ok) goto done;
    }

    error = "Cannot set up MCP HTTP request";
#define SET(k, v) do { if (curl_easy_setopt(curl, CURLOPT_##k, (v)) != CURLE_OK) goto done; } while (0)
    SET(CURLU, url);
    SET(PROTOCOLS_STR, scheme);
    SET(FOLLOWLOCATION, 0L);
    SET(PROXY, "");
    SET(NOSIGNAL, 1L);
    SET(SSL_VERIFYPEER, 1L);
    SET(SSL_VERIFYHOST, 2L);
    SET(HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    if (plain) SET(PREREQFUNCTION, require_loopback);
    SET(HTTPHEADER, headers);
    SET(POSTFIELDSIZE_LARGE, (curl_off_t)len);
    SET(POSTFIELDS, body);
    SET(WRITEFUNCTION, receive_body);
    SET(WRITEDATA, &r);
    SET(HEADERFUNCTION, receive_header);
    SET(HEADERDATA, &r);
    uint64_t now = mp_now();
    if (end <= now) {
        error = "MCP HTTP request timed out";
        goto done;
    }
    if (mp_cancel_fd >= 0) {
        SET(NOPROGRESS, 0L);
        SET(XFERINFOFUNCTION, cancel_http);
        if (mp_cancelled()) {
            error = "MCP interrupted";
            goto done;
        }
    }
    SET(TIMEOUT_MS, end - now > LONG_MAX ? LONG_MAX : (long)(end - now));
#undef SET

    CURLcode result = curl_easy_perform(curl);
    if (result != CURLE_OK && !(result == CURLE_WRITE_ERROR && r.reply)) {
        error = r.error ? r.error : result == CURLE_OPERATION_TIMEDOUT ?
                "MCP HTTP request timed out" : result == CURLE_ABORTED_BY_CALLBACK ?
                "MCP interrupted" : "MCP HTTP transfer failed";
        goto done;
    }
    long status = 0;
    error = "Unexpected MCP HTTP status";
    if (curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK) goto done;
    if (!r.id) {
        if (status == 202 || status == 204) reply = json_null();
        goto done;
    }
    if (status < 200 || status >= 300 || status == 202 || status == 204) goto done;
    if (r.reply) {
        reply = r.reply;
        r.reply = NULL;
    } else reply = mp_http_decode(r.body ? r.body : "", r.used, r.id, &error);
    if (reply && r.session) {
        free(s->session);
        s->session = r.session;
        r.session = NULL;
    }

done:
    if (!reply) *err = error;
    json_decref(r.reply);
    free(r.session);
    free(r.body);
    if (curl) curl_easy_cleanup(curl);
    curl_slist_free_all(headers);
    if (url) curl_url_cleanup(url);
    curl_free(scheme);
    curl_free(host);
    free(body);
    return reply;
}
