#include <curl/curl.h>
#include <string.h>

// Keep this allowlist narrow: other proxy profiles still use their own transport.
static const struct {
    const char *type;
    const char *auth;
} profiles[] = {
    {"agy-bin", "Authorization: Bearer "},
    {"claude-bin", "Authorization: Bearer "},
    {"zen", "Authorization: Bearer "},
    {"chatgpt", "Authorization: Bearer "},
    {"copilot", "Authorization: Bearer "},
    {"bedrock", "Authorization: Bearer "},
    {"grok", "Authorization: Bearer "},
    {"openrouter", "Authorization: Bearer "},
    {"xai", "Authorization: Bearer "},
    {"venice", "Authorization: Bearer "},
    {"nearai", "Authorization: Bearer "},
    {"sambanova", "Authorization: Bearer "},
    {"obscurify", "Authorization: Bearer "},
    {"openai", "Authorization: Bearer "},
    {"anthropic", "X-Api-Key: "},
    {"gemini", "X-Goog-Api-Key: "},
    {"vllm", "Authorization: Bearer "},
    {"openai_compatible", "Authorization: Bearer "},
};

static const char discovery_capabilities[] =
    "X-Term-LLM-Proxy-Capabilities: classification, classification-default, "
    "classification-names, embedding-names, embedding-default, stall-guard, mcp, on-refusal";

static void wipe(char *s, size_t n) {
    volatile char *p = s;
    while (n--) *p++ = 0;
}

static int append(struct curl_slist **out, const char *line) {
    struct curl_slist *next = curl_slist_append(*out, line);
    if (!next) return -1;
    *out = next;
    return 0;
}

int delegated_headers(const char *type, const char *token, int discovery, struct curl_slist **out) {
    if (!type || !token || !out) return -1;
    const char *auth = NULL;
    for (size_t i = 0; i < sizeof profiles / sizeof *profiles; ++i) {
        if (!strcmp(type, profiles[i].type)) {
            auth = profiles[i].auth;
            break;
        }
    }
    if (!auth) return -1;
    if (discovery) auth = "Authorization: Bearer ";

    // Require the SDK's scoped-token minimum and reject whitespace and HTTP control bytes.
    enum { TOKEN_MAX = 8191 };
    size_t n = 0;
    for (; token[n]; ++n) {
        unsigned char c = token[n];
        if (n == TOKEN_MAX || c <= ' ' || c == 0x7f) return -1;
    }
    if (n < 16) return -1;

    char line[TOKEN_MAX + sizeof("Authorization: Bearer ")];
    size_t prefix = strlen(auth);
    memcpy(line, auth, prefix);
    memcpy(line + prefix, token, n + 1);
    struct curl_slist *pending = NULL;
    int failed = append(&pending, line);
    wipe(line, prefix + n);
    if (failed) return -1;

    if (discovery) {
        if (append(&pending, discovery_capabilities)) goto fail;
    } else {
        if (append(&pending, "X-Term-LLM-Proxy-App: term-llm")) goto fail;
        if (!strcmp(type, "anthropic") && append(&pending, "Anthropic-Version: 2023-06-01")) goto fail;
        if (!strcmp(type, "openrouter") &&
            (append(&pending, "HTTP-Referer: https://github.com/term-llm/term-llm") ||
             append(&pending, "X-Title: term-llm"))) goto fail;
    }

    // Publish only a complete list; the caller retains ownership of its existing headers.
    while (*out) out = &(*out)->next;
    *out = pending;
    return 0;

fail:
    wipe(pending->data, prefix + n);
    curl_slist_free_all(pending);
    return -1;
}
