// One classification HTTP exchange at a time. Blood names a configured
// provider and a discovered mount; the proxy token and vendor key are resolved
// here and never cross that boundary. No redirects, no HTTP proxy, no error
// bodies in messages, and bounded replies.
#include "macos/compat.h"
#include "internal/classify/transport/http.h"

#include <curl/curl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

extern int cfg_provider_token(const char *, const char *, char *, size_t);
extern int delegated_tag_token(char *, size_t, const char *);
extern int img_valid_root(const char *);

enum { BODY_LIMIT = 1048576, TOKEN_CAP = 8192, ROOT_CAP = 2048, URL_CAP = 4096 };
// step() results below 100. Larger values are HTTP statuses.
enum { FAILED = 0, TIMED_OUT = 1, OVERSIZED = 2, PENDING = 3, INPUT = 4 };

static struct {
    json_t *config;
    CURLM *multi;
    CURL *easy;
    struct curl_slist *headers;
    unsigned char *reply;
    size_t length, capacity;
    uint64_t retry_after_ms;
    int oversized;
} session;

void classify_snapshot(json_t *root) {
    json_decref(session.config);
    session.config = json_incref(root);
}

static const char *text(json_t *object, const char *key) {
    const char *value = json_string_value(json_object_get(object, key));
    return value && strlen(value) == json_string_length(json_object_get(object, key)) ? value : "";
}

uint64_t term_classify_stop(void) {
    if (session.multi && session.easy) curl_multi_remove_handle(session.multi, session.easy);
    if (session.easy) curl_easy_cleanup(session.easy);
    if (session.multi) curl_multi_cleanup(session.multi);
    for (struct curl_slist *h = session.headers; h; h = h->next) explicit_bzero(h->data, strlen(h->data));
    curl_slist_free_all(session.headers);
    free(session.reply);
    session.multi = NULL;
    session.easy = NULL;
    session.headers = NULL;
    session.reply = NULL;
    session.length = session.capacity = 0;
    session.retry_after_ms = 0;
    session.oversized = 0;
    return 0;
}

// A root without its trailing slash, restricted to HTTPS or loopback HTTP.
static int copy_root(const char *value, char out[ROOT_CAP]) {
    size_t n = strlen(value);
    if (!n || n >= ROOT_CAP || !img_valid_root(value)) return 0;
    memcpy(out, value, n + 1);
    if (out[n - 1] == '/') out[n - 1] = 0;
    return 1;
}

static int usable_token(const char *token) {
    size_t n = 0;
    for (; token[n]; ++n)
        if ((unsigned char)token[n] <= ' ' || token[n] == 0x7f) return 0;
    return n > 0;
}

// Go requires a scoped client token of at least 16 characters.
static int proxy_credential(const char *path, char root[ROOT_CAP], char token[TOKEN_CAP]) {
    json_t *proxy = json_object_get(session.config, "proxy");
    const char *configured = text(proxy, "token");
    if (!copy_root(text(proxy, "url"), root) || !*configured || strlen(configured) >= TOKEN_CAP) return 0;
    strcpy(token, configured);
    if (!cfg_provider_token(path, root, token, TOKEN_CAP) || strlen(token) < 16 || !usable_token(token)) return 0;
    json_t *tag = json_object_get(proxy, "tag");
    if (tag && !json_is_string(tag)) return 0;
    return delegated_tag_token(token, TOKEN_CAP, text(proxy, "tag"));
}

// Literal values and ${NAME}. Command, 1Password, file and SRV references are
// not resolved for classifiers, so they fail rather than being sent verbatim.
static const char *literal_or_env(const char *value) {
    size_t n = strlen(value);
    if (n > 3 && n < 256 && value[0] == '$' && value[1] == '{' && value[n - 1] == '}') {
        char name[256];
        memcpy(name, value + 2, n - 3);
        name[n - 3] = 0;
        const char *found = getenv(name);
        return found ? found : "";
    }
    if (strchr(value, '$') || !strncmp(value, "op://", 5) || !strncmp(value, "file://", 7) ||
        !strncmp(value, "srv://", 6)) return "";
    return value;
}

static int direct_credential(const char *name, char root[ROOT_CAP], char token[TOKEN_CAP]) {
    static const char standard[] = "https://api.typesafe.ai";
    json_t *classify = json_object_get(session.config, "classify");
    json_t *entry = json_object_get(json_object_get(classify, "providers"), name);
    if (entry && !json_is_object(entry)) return 0;
    if (json_object_get(entry, "headers")) return 0; // Extra headers are not ported.
    json_t *base = json_object_get(entry, "base_url"), *key = json_object_get(entry, "api_key");
    if ((base && !json_is_string(base)) || (key && !json_is_string(key))) return 0;
    const char *url = base ? literal_or_env(text(entry, "base_url")) : standard;
    if (base && !*text(entry, "base_url")) url = standard;
    if (!copy_root(url, root)) return 0;
    const char *secret = literal_or_env(text(entry, "api_key"));
    // The shared environment key belongs to the built-in endpoint only.
    if (!*text(entry, "api_key")) secret = !strcmp(root, standard) ? getenv("TYPESAFE_API_KEY") : "";
    if (!secret || strlen(secret) >= TOKEN_CAP) return 0;
    // Keys routinely arrive with a trailing newline.
    size_t n = strlen(secret);
    while (n && (secret[n - 1] == '\n' || secret[n - 1] == '\r' || secret[n - 1] == ' ')) --n;
    memcpy(token, secret, n);
    token[n] = 0;
    return usable_token(token);
}

static size_t receive(char *data, size_t size, size_t count, void *context) {
    (void)context;
    if (!size || !count || count > (BODY_LIMIT - session.length) / size) {
        session.oversized = 1;
        return 0;
    }
    size_t amount = size * count, need = session.length + amount;
    if (need > session.capacity) {
        size_t capacity = session.capacity ? session.capacity : 4096;
        while (capacity < need) capacity *= 2;
        void *next = realloc(session.reply, capacity);
        if (!next) return 0;
        session.reply = next;
        session.capacity = capacity;
    }
    memcpy(session.reply + session.length, data, amount);
    session.length = need;
    return amount;
}

// Retry-After-Ms, or Retry-After in seconds. An HTTP date counts as too long to
// wait for, so the request fails instead of being retried early.
static size_t receive_header(char *data, size_t size, size_t count, void *context) {
    (void)context;
    size_t n = size * count;
    static const struct { const char *name; uint64_t scale; } kinds[] = {
        {"retry-after-ms:", 1}, {"retry-after:", 1000}};
    for (size_t k = 0; k < 2; ++k) {
        size_t prefix = strlen(kinds[k].name);
        if (n <= prefix || strncasecmp(data, kinds[k].name, prefix)) continue;
        size_t i = prefix;
        while (i < n && data[i] == ' ') ++i;
        uint64_t value = 0;
        size_t digits = 0;
        for (; i < n && data[i] >= '0' && data[i] <= '9' && digits < 9; ++i, ++digits)
            value = value * 10 + (uint64_t)(data[i] - '0');
        if (digits && value) {
            if (k == 0 || !session.retry_after_ms) session.retry_after_ms = value * kinds[k].scale;
        } else if (k == 1 && n > prefix + 6) {
            session.retry_after_ms = UINT32_MAX;
        }
    }
    return n;
}

static int append(const char *line) {
    struct curl_slist *next = curl_slist_append(session.headers, line);
    if (!next) return 0;
    session.headers = next;
    return 1;
}

static int mount_safe(const char *mount) {
    size_t n = strlen(mount);
    if (!n || n > 512 || mount[0] != '/' || mount[n - 1] == '/' || strstr(mount, "//") ||
        strstr(mount, "/./") || strstr(mount, "/../")) return 0;
    for (size_t i = 0; i < n; ++i) {
        char c = mount[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
              c == '/' || c == '-' || c == '_' || c == '.' || c == '~')) return 0;
    }
    return 1;
}

static int bytes_copy(const uint8_t *data, size_t n, char *out, size_t capacity) {
    if (n >= capacity || (n && memchr(data, 0, n))) return 0;
    if (n) memcpy(out, data, n);
    out[n] = 0;
    return 1;
}

// Whether the credentials a call would need are usable, so setup can fail as
// Go's eager client construction does.
uint64_t term_classify_ready(const uint8_t *path, size_t path_length, const uint8_t *provider,
                             size_t provider_length, uint64_t proxied) {
    char file[4096], name[129], root[ROOT_CAP], token[TOKEN_CAP];
    if (!session.config || !bytes_copy(path, path_length, file, sizeof file) ||
        !bytes_copy(provider, provider_length, name, sizeof name)) return 0;
    int ready = proxied ? proxy_credential(file, root, token) : direct_credential(name, root, token);
    explicit_bzero(token, sizeof token);
    return ready != 0;
}

// With an empty body this is proxy discovery (provider and mount unused).
// Otherwise POST <mount>/v1/systemone, or the direct provider when mount is
// empty. Returns PENDING once the transfer is queued.
uint64_t term_classify_start(const uint8_t *path, size_t path_length, const uint8_t *provider,
                             size_t provider_length, const uint8_t *mount, size_t mount_length,
                             const uint8_t *body, size_t body_length, uint64_t ms) {
    char file[4096], name[129], prefix[513], root[ROOT_CAP], token[TOKEN_CAP], url[URL_CAP];
    char authorization[TOKEN_CAP + 32];
    term_classify_stop();
    if (!session.config || !ms || ms > 86400000 || body_length > BODY_LIMIT ||
        !bytes_copy(path, path_length, file, sizeof file) ||
        !bytes_copy(provider, provider_length, name, sizeof name) ||
        !bytes_copy(mount, mount_length, prefix, sizeof prefix)) return FAILED;
    const int discovery = !body_length, proxied = discovery || *prefix;
    uint64_t result = FAILED;
    if (proxied ? !proxy_credential(file, root, token) : !direct_credential(name, root, token)) goto done;
    if (*prefix && !mount_safe(prefix)) goto done;
    int written = snprintf(url, sizeof url, "%s%s%s", root, discovery ? "" : prefix,
                           discovery ? "/_proxy/client/v2/providers" : "/v1/systemone");
    if (written < 0 || (size_t)written >= sizeof url) goto done;
    snprintf(authorization, sizeof authorization, "Authorization: Bearer %s", token);
    if (!append(authorization) || !append("Accept: application/json")) goto done;
    if (discovery) {
        // Only what services() and the classifier actually implement.
        if (!append("X-Term-LLM-Proxy-Capabilities: classification, classification-default, "
                    "classification-names")) goto done;
    } else if (!append("Content-Type: application/json") || !append("Expect:") ||
               (proxied && !append("X-Term-LLM-Proxy-App: term-llm"))) goto done;
    session.easy = curl_easy_init();
    session.multi = curl_multi_init();
    if (!session.easy || !session.multi) goto done;
#define SET(option, value) do { if (curl_easy_setopt(session.easy, CURLOPT_##option, value) != CURLE_OK) goto done; } while (0)
    SET(URL, url);
    SET(HTTPHEADER, session.headers);
    SET(PROXY, "");
    SET(NOSIGNAL, 1L);
    SET(FOLLOWLOCATION, 0L);
    SET(PROTOCOLS_STR, "https,http");
    SET(SSL_VERIFYPEER, 1L);
    SET(SSL_VERIFYHOST, 2L);
    SET(USERAGENT, "term-llm/blood");
    SET(WRITEFUNCTION, receive);
    SET(HEADERFUNCTION, receive_header);
    SET(CONNECTTIMEOUT_MS, 10000L);
    SET(TIMEOUT_MS, (long)ms);
    if (!discovery) {
        SET(POSTFIELDSIZE_LARGE, (curl_off_t)body_length);
        SET(COPYPOSTFIELDS, (const char *)body);
    }
#undef SET
    if (curl_multi_add_handle(session.multi, session.easy) == CURLM_OK) result = PENDING;
done:
    explicit_bzero(token, sizeof token);
    explicit_bzero(authorization, sizeof authorization);
    if (result != PENDING) term_classify_stop();
    return result;
}

// Bounded even when the peer sends nothing. INPUT asks the caller to read the
// terminal. Any other result above INPUT is an HTTP status.
uint64_t term_classify_step(uint64_t keyboard) {
    int active = 0, count = 0;
    uint64_t result = FAILED;
    if (!session.multi || curl_multi_perform(session.multi, &active) != CURLM_OK) return FAILED;
    if (active) {
        struct curl_waitfd input = {STDIN_FILENO, CURL_WAIT_POLLIN, 0};
        if (curl_multi_poll(session.multi, keyboard ? &input : NULL, keyboard ? 1 : 0, 50, &count) != CURLM_OK)
            return FAILED;
        return input.revents ? INPUT : PENDING;
    }
    CURLMsg *message = curl_multi_info_read(session.multi, &count);
    if (message && message->msg == CURLMSG_DONE) {
        CURLcode status = message->data.result;
        long http = 0;
        if (session.oversized) result = OVERSIZED;
        else if (status == CURLE_OK &&
                 curl_easy_getinfo(session.easy, CURLINFO_RESPONSE_CODE, &http) == CURLE_OK && http >= 100)
            result = (uint64_t)http;
        else if (status == CURLE_OPERATION_TIMEDOUT) result = TIMED_OUT;
    }
    return result;
}

uint64_t term_classify_retry_after(void) { return session.retry_after_ms; }

// Only successful replies are handed to Blood. Copies once and ends the exchange.
uint64_t term_classify_read(uint8_t *out, size_t capacity) {
    long code = 0;
    size_t n = session.length;
    if (!session.easy || curl_easy_getinfo(session.easy, CURLINFO_RESPONSE_CODE, &code) != CURLE_OK ||
        code != 200 || !n || n > capacity) n = 0;
    if (n) memcpy(out, session.reply, n);
    term_classify_stop();
    return n;
}
