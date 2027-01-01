#include "internal/llm/factory/provider.h"
#include <arpa/inet.h>
#include <strings.h>

#define PROVIDER_URL_MAX 8192
#define PROVIDER_MODEL_MAX 1024

static int unreserved(unsigned char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '-' || c == '.' || c == '_' || c == '~';
}

static int hex(unsigned char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int safe_path(const char *p)
{
    if (!*p) return 1;
    while (*p) {
        if (*p++ != '/' || *p == '/') return 0;
        int dots = 0, other = 0;
        for (; *p && *p != '/'; p++) {
            unsigned char c = (unsigned char)*p;
            if (c == '%') {
                if (!p[1] || !p[2]) return 0;
                int hi = hex((unsigned char)p[1]), lo = hex((unsigned char)p[2]);
                if (hi < 0 || lo < 0) return 0;
                c = (unsigned char)(hi * 16 + lo);
                // Reject encoded delimiters, controls, and nested escapes.
                if (!unreserved(c)) return 0;
                p += 2;
            } else if (!unreserved(c) && !strchr("!$&'()*+,=:@", c)) {
                return 0;
            }
            if (c == '.') dots++;
            else other = 1;
        }
        if (!other && (dots == 1 || dots == 2)) return 0;
    }
    return 1;
}

// Check the raw spelling: libcurl normalizes abbreviated, octal and integer IPv4.
static int loopback(const char *authority, const char *end)
{
    const char *host = authority, *stop;
    char text[INET6_ADDRSTRLEN];
    size_t n;
    if (*authority == '[') {
        host++;
        stop = memchr(host, ']', (size_t)(end - host));
        if (!stop || (stop + 1 != end && stop[1] != ':')) return 0;
    } else {
        stop = memchr(host, ':', (size_t)(end - host));
        if (!stop) stop = end;
    }
    n = (size_t)(stop - host);
    if (!n || n >= sizeof(text)) return 0;
    memcpy(text, host, n);
    text[n] = '\0';
    if (*authority == '[') {
        struct in6_addr addr;
        return inet_pton(AF_INET6, text, &addr) == 1 && IN6_IS_ADDR_LOOPBACK(&addr);
    }
    struct in_addr addr;
    return inet_pton(AF_INET, text, &addr) == 1 && (ntohl(addr.s_addr) >> 24) == 127;
}

static const char *validated_path(const char *url)
{
    if (!url || strlen(url) > PROVIDER_URL_MAX) return NULL;
    int plain = !strncasecmp(url, "http://", 7);
    if (!plain && strncasecmp(url, "https://", 8)) return NULL;
    for (const unsigned char *p = (const unsigned char *)url; *p; p++)
        if (*p <= ' ' || *p >= 0x7f || *p == '\\' || *p == '?' || *p == '#') return NULL;
    const char *authority = url + (plain ? 7 : 8);
    const char *path = authority + strcspn(authority, "/");
    size_t n = (size_t)(path - authority);
    if (!n || memchr(authority, '@', n) || memchr(authority, '%', n) ||
        (plain && !loopback(authority, path)) || !safe_path(path)) return NULL;

    CURLU *parsed = curl_url();
    if (!parsed) return NULL;
    CURLUcode rc = curl_url_set(parsed, CURLUPART_URL, url,
                               CURLU_DISALLOW_USER | CURLU_PATH_AS_IS);
    curl_url_cleanup(parsed);
    return rc == CURLUE_OK ? path : NULL;
}

static int read_override(json_t *entry, const char *key, const char **out)
{
    *out = NULL;
    json_t *node = entry ? json_object_get(entry, key) : NULL;
    if (!node) return 1;
    const char *value = json_string_value(node);
    if (!value || strlen(value) != json_string_length(node)) return 0;
    if (*value) *out = value;
    return 1;
}

static char *escape_model(const char *model)
{
    if (!model || !*model || strlen(model) > PROVIDER_MODEL_MAX) return NULL;
    // A slash in the model is encoded as data. Still reject traversal if an
    // intermediary decodes it before routing, and disallow double escapes.
    const char *part = model;
    for (const char *p = model;; p++) {
        unsigned char c = (unsigned char)*p;
        if (!c || c == '/') {
            size_t n = (size_t)(p - part);
            if (!n || (part[0] == '.' && (n == 1 || (n == 2 && part[1] == '.')))) return NULL;
            if (!c) break;
            part = p + 1;
        } else if (c < ' ' || c == 0x7f || c == '\\' || c == '%' || c == ';') {
            return NULL;
        }
    }
    return curl_easy_escape(NULL, model, (int)strlen(model));
}

char *provider_oc_escape_model(const char *model)
{
    char *encoded = escape_model(model);
    if (!encoded) return NULL;
    // Match Go's PathEscape for accepted selector characters: slashes stay
    // encoded but a colon is literal in a path segment.
    char *dst = encoded;
    for (const char *src = encoded; *src;) {
        if (!strncmp(src, "%3A", 3)) { *dst++ = ':'; src += 3; }
        else *dst++ = *src++;
    }
    *dst = '\0';
    return encoded;
}

char *provider_endpoint(const ProviderSpec *spec, json_t *entry, const char *model, int listing)
{
    if (!spec || !spec->wire) return NULL;
    const char *wire = spec->wire;
    const char *prefix = "", *suffix = NULL, *escaped = "";
    char *encoded = NULL;
    int chat = !strcmp(wire, "chat"), ollama = !strcmp(wire, "ollama");
    int responses = !strcmp(wire, "responses"), anthropic = !strcmp(wire, "anthropic");
    int gemini = !strcmp(wire, "gemini");
    if (!(chat || ollama || responses || anthropic || gemini)) return NULL;

    const char *url = NULL;
    // A full compatible URL names the inference route, not the model catalog.
    if (chat && !listing) {
        if (!read_override(entry, "url", &url)) return NULL;
        if (url) {
            if (!validated_path(url)) return NULL;
            size_t n = strlen(url) + 1;
            char *copy = malloc(n);
            if (copy) memcpy(copy, url, n);
            return copy;
        }
    }
    if (!read_override(entry, "base_url", &url)) return NULL;
    if (!url) url = spec->root;
    if (gemini && !strcmp(spec->name, "opencode-go") && url &&
        (!strcmp(url, spec->root) || !strcmp(url, "https://opencode.ai/zen/go/v1/")))
        url = "https://opencode.ai/inference/go/v1";
    const char *path = validated_path(url);
    if (!path) return NULL;
    size_t root_len = strlen(url);
    if (root_len > (size_t)(path - url) && url[root_len - 1] == '/') root_len--;

    if (listing) {
        suffix = ollama ? "/api/tags" : "/models";
        // Ollama's native tags route is beside, not inside, its /v1 API.
        if (ollama && root_len - (size_t)(path - url) >= 3 &&
            !memcmp(url + root_len - 3, "/v1", 3)) root_len -= 3;
    } else if (ollama) {
        const char *completion = "/chat/completions";
        size_t path_len = root_len - (size_t)(path - url), completion_len = strlen(completion);
        if (path_len >= completion_len && !memcmp(url + root_len - completion_len, completion, completion_len))
            suffix = "";
        else
            suffix = path_len >= 3 && !memcmp(url + root_len - 3, "/v1", 3) ? completion : "/v1/chat/completions";
    } else if (chat) {
        suffix = "/chat/completions";
    } else if (responses) {
        suffix = "/responses";
    } else if (anthropic) {
        // The Go gateway accepts a base with or without the API version.
        suffix = !strcmp(spec->name, "opencode-go") &&
                 (root_len < 3 || strncmp(url + root_len - 3, "/v1", 3)) ? "/v1/messages" : "/messages";
    } else if (gemini) {
        encoded = !strcmp(spec->name, "opencode-go") ? provider_oc_escape_model(model) : escape_model(model);
        if (!encoded) return NULL;
        prefix = "/models/";
        escaped = encoded;
        suffix = ":streamGenerateContent?alt=sse";
    } else {
        return NULL;
    }

    size_t a = strlen(prefix), b = strlen(escaped), c = strlen(suffix);
    size_t n = root_len + a + b + c;
    char *result = n <= PROVIDER_URL_MAX ? malloc(n + 1) : NULL;
    if (result) {
        memcpy(result, url, root_len);
        memcpy(result + root_len, prefix, a);
        memcpy(result + root_len + a, escaped, b);
        memcpy(result + root_len + a + b, suffix, c + 1);
    }
    curl_free(encoded);
    return result;
}
