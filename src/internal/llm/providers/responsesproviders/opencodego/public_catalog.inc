/* Separate OpenCode metadata origin. The only inputs are the operator's
 * catalog environment setting and remaining time; no scoped binding or
 * catalog response is ever used to construct the URL. */
#include <ctype.h>
#include <strings.h>

// Resolve once at launch, before either discovery or credential handling.
static int opencode_public_prepare(void) {
    const char *root = getenv("OPENCODE_CATALOG_BASE_URL");
    if (!root) root = "";
    size_t skip;
    while ((skip = provider_go_space((const unsigned char *)root))) root += skip;
    const char *end = root;
    for (const char *p = root; *p;) {
        skip = provider_go_space((const unsigned char *)p);
        if (skip) p += skip;
        else end = ++p;
    }
    if (end == root) {
        root = "https://models.opencode.ai";
        end = root + strlen(root);
    }
    while (end > root && end[-1] == '/') end--;

    static const char suffix[] = "/api.json";
    char *endpoint = pv.oc.public_endpoint;
    const size_t capacity = sizeof pv.oc.public_endpoint;
    size_t n = (size_t)(end - root);
    if (n > capacity - sizeof suffix) return 0;
    size_t scheme = !strncasecmp(root, "https://", 8) ? 8 :
                    !strncasecmp(root, "http://", 7) ? 7 : 0;
    if (!scheme || n <= scheme) return 0;
    const char *authority = root + scheme;
    const char *path = memchr(authority, '/', (size_t)(end - authority));
    if (!path) path = end;
    size_t authority_len = (size_t)(path - authority);
    if (!authority_len || memchr(authority, '@', authority_len) ||
        memchr(authority, '\\', authority_len)) return 0;
    for (const char *p = root; p < end; p++) {
        unsigned char c = (unsigned char)*p;
        if (c < ' ' || c == 0x7f || c == '?' || c == '#') return 0;
    }
    // Keep the configured path prefix as written, including valid escapes,
    // and percent-encode bytes that are not valid in the request path.
    static const char hex[] = "0123456789ABCDEF";
    size_t used = (size_t)(path - root);
    memcpy(endpoint, root, used);
    for (const char *p = path; p < end; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '%' && (end - p < 3 || !isxdigit((unsigned char)p[1]) ||
                        !isxdigit((unsigned char)p[2]))) return 0;
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || strchr("-._~!$&'()*+,;=:@[]/%", c)) {
            if (used >= capacity - sizeof suffix) return 0;
            endpoint[used++] = (char)c;
        } else {
            if (used > capacity - sizeof suffix - 3) return 0;
            endpoint[used++] = '%';
            endpoint[used++] = hex[c >> 4];
            endpoint[used++] = hex[c & 15];
        }
    }
    memcpy(endpoint + used, suffix, sizeof suffix);

    CURLU *parsed = curl_url();
    if (!parsed) return 0;
    char *host = NULL;
    int ok = !curl_url_set(parsed, CURLUPART_URL, endpoint, CURLU_DISALLOW_USER | CURLU_PATH_AS_IS) &&
        !curl_url_get(parsed, CURLUPART_HOST, &host, 0) && *host;
    curl_free(host);
    curl_url_cleanup(parsed);
    return ok;
}

static int opencode_public_start(uint64_t remaining_ms) {
    if (!remaining_ms || !*pv.oc.public_endpoint) return 0;
    // Go's model catalog refresh is bounded by 10 seconds.
    return !http_start_impl(pv.oc.public_endpoint, NULL, remaining_ms > 10000 ? 10000 : remaining_ms, 1);
}
