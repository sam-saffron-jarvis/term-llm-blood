#include "internal/llm/factory/provider.h"

#define PROVIDER_HEADER_NAME_MAX 128
#define PROVIDER_HEADER_VALUE_MAX 8192
#define PROVIDER_HEADER_COUNT_MAX 64

typedef struct { const char *s; size_t n; } HeaderText;

static unsigned char ascii_lower(unsigned char c) {
    return c >= 'A' && c <= 'Z' ? (unsigned char)(c + ('a' - 'A')) : c;
}

static int same_text(HeaderText a, HeaderText b) {
    if (a.n != b.n) return 0;
    for (size_t i = 0; i < a.n; ++i)
        if (ascii_lower(a.s[i]) != ascii_lower(b.s[i])) return 0;
    return 1;
}

static int matches(HeaderText a, const char *s) {
    return same_text(a, (HeaderText){s, strlen(s)});
}

static int starts_with(HeaderText a, const char *s) {
    size_t n = strlen(s);
    return a.n >= n && same_text((HeaderText){a.s, n}, (HeaderText){s, n});
}

static void trim(HeaderText *t) {
    while (t->n && (t->s[0] == ' ' || t->s[0] == '\t')) { ++t->s; --t->n; }
    while (t->n && (t->s[t->n - 1] == ' ' || t->s[t->n - 1] == '\t')) --t->n;
}

static int header_text(HeaderText *t, size_t max) {
    if (t->n > max) return -1;
    for (size_t i = 0; i < t->n; ++i) {
        unsigned char c = t->s[i];
        if ((c < 0x20 && c != '\t') || c == 0x7f) return -1;
    }
    trim(t);
    return 0;
}

static int config_text(json_t *v, HeaderText *out) {
    if (!json_is_string(v)) return -1;
    *out = (HeaderText){json_string_value(v), json_string_length(v)};
    return header_text(out, PROVIDER_HEADER_VALUE_MAX);
}

static int header_token(HeaderText name) {
    if (!name.n) return 0;
    for (size_t i = 0; i < name.n; ++i) {
        unsigned char c = ascii_lower(name.s[i]);
        if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') &&
            !strchr("!#$%&'*+-.^_`|~", c)) return 0;
    }
    return 1;
}

static int managed_header(HeaderText name, const ProviderSpec *spec) {
    static const char *const common[] = {
        "authorization", "proxy-authorization", "proxy-authenticate", "host",
        "content-type", "content-length", "accept", "user-agent", "content-encoding",
        "accept-encoding", "connection", "keep-alive", "proxy-connection",
        "transfer-encoding", "trailer", "te", "upgrade", "expect", "cookie",
        "set-cookie", "x-amz-security-token", "x-amz-date", "x-amz-content-sha256",
        "api-key", "x-api-key", "x-goog-api-key", NULL
    };
    for (size_t i = 0; common[i]; ++i)
        if (matches(name, common[i])) return 1;
    if (starts_with(name, "sec-websocket-") || starts_with(name, "x-term-llm-")) return 1;
    if (!strcmp(spec->name,"opencode-go") && starts_with(name,"x-opencode-")) return 1;
    if (!strcmp(spec->name,"opencode-go") && matches(name,"anthropic-beta")) return 1;
    if (strcmp(spec->wire, "anthropic") == 0) return matches(name, "anthropic-version");
    if (strcmp(spec->wire, "gemini") == 0)
        return matches(name, "x-goog-user-project") || matches(name, "x-goog-api-client");
    if (strcmp(spec->wire, "responses") == 0)
        return matches(name, "session-id") || matches(name, "session_id") ||
               matches(name, "openai-beta") || matches(name, "origin");
    if (strcmp(spec->name, "openrouter") == 0)
        return matches(name, "http-referer") || matches(name, "x-title");
    return 0;
}

static void wipe(char *s, size_t n) {
    volatile char *p = s;
    while (n--) *p++ = 0;
}

static int append_header(struct curl_slist **headers, HeaderText name,
                         const char *prefix, HeaderText value) {
    char line[PROVIDER_HEADER_NAME_MAX + PROVIDER_HEADER_VALUE_MAX + sizeof(": Bearer ")];
    size_t prefix_len = strlen(prefix), n = name.n;
    memcpy(line, name.s, n);
    memcpy(line + n, ": ", 2); n += 2;
    memcpy(line + n, prefix, prefix_len); n += prefix_len;
    memcpy(line + n, value.s, value.n); n += value.n;
    line[n] = '\0';
    struct curl_slist *next = curl_slist_append(*headers, line);
    wipe(line, n);
    if (!next) return -1;
    *headers = next;
    return 0;
}

static int named_header(struct curl_slist **headers, const char *name, HeaderText value) {
    return append_header(headers, (HeaderText){name, strlen(name)}, "", value);
}

static int configured_headers(struct curl_slist **out, json_t *entry, const ProviderSpec *spec) {
    json_t *map = json_object_get(entry, "headers");
    if (!map || json_is_null(map)) return 0;
    if (!json_is_object(map) || json_object_size(map) > PROVIDER_HEADER_COUNT_MAX) return -1;

    HeaderText seen[PROVIDER_HEADER_COUNT_MAX];
    size_t count = 0;
    for (void *it = json_object_iter(map); it; it = json_object_iter_next(map, it)) {
        HeaderText name = {json_object_iter_key(it), json_object_iter_key_len(it)}, value;
        if (header_text(&name, PROVIDER_HEADER_NAME_MAX) || !header_token(name) ||
            managed_header(name, spec) || config_text(json_object_iter_value(it), &value)) return -1;
        for (size_t i = 0; i < count; ++i)
            if (same_text(seen[i], name)) return -1;
        seen[count++] = name;
        if (value.n && append_header(out, name, "", value)) return -1;
    }
    return 0;
}

static int attribution_header(struct curl_slist **out, json_t *entry,
                              const char *field, const char *name, const char *fallback) {
    HeaderText value = {fallback, strlen(fallback)};
    json_t *v = json_object_get(entry, field);
    if (v && !json_is_null(v) && config_text(v, &value)) return -1;
    return value.n ? named_header(out, name, value) : 0;
}

int provider_headers(const ProviderSpec *spec, json_t *entry, const char *name, struct curl_slist **headers) {
    if (!spec || !spec->name || !spec->wire || !spec->credential || !headers ||
        (entry && !json_is_object(entry))) return -1;
    if (strcmp(spec->wire, "sdk") == 0 || strcmp(spec->wire, "chatgpt") == 0) return -1;
    int required = strcmp(spec->credential, "api_key") == 0;
    int venice = strcmp(spec->name, "venice") == 0;
    if (venice && !entry) return -1;

    HeaderText key = {"", 0};
    json_t *v = json_object_get(entry, "api_key");
    if (v && !json_is_null(v) && config_text(v, &key)) return -1;
    if (!key.n) {
        const char *env = NULL;
        if (required) env = spec->env;
        else if (strcmp(spec->name, "vllm") == 0 && name && strcmp(name, "vllm") == 0)
            env = "VLLM_API_KEY";
        char custom[160];
        if(!strcmp(spec->name,"openai_compatible") && name && !provider_spec(name) && provider_valid_name(name)) {
            size_t i=0;
            for(;name[i];++i)custom[i]=(name[i]>='a' && name[i]<='z')?name[i]-32:name[i];
            strcpy(custom+i,"_API_KEY");env=custom;
        }
        const char *s = env && *env ? getenv(env) : NULL;
        if (s) {
            key = (HeaderText){s, strlen(s)};
            if (header_text(&key, PROVIDER_HEADER_VALUE_MAX)) return -1;
        }
    }
    if (venice && starts_with(key, "bearer ")) {
        key.s += sizeof("bearer ") - 1;
        key.n -= sizeof("bearer ") - 1;
        trim(&key);
    }
    if (required && !key.n) return -1;

    struct curl_slist *pending = NULL;
    if (strcmp(spec->wire, "anthropic") == 0) {
        if (named_header(&pending, "x-api-key", key) ||
            named_header(&pending, "anthropic-version", (HeaderText){"2023-06-01", 10})) goto fail;
    } else if (strcmp(spec->wire, "gemini") == 0) {
        if (named_header(&pending, "x-goog-api-key", key)) goto fail;
        if (!strcmp(spec->name, "opencode-go") &&
            append_header(&pending, (HeaderText){"Authorization",13}, "Bearer ", key)) goto fail;
    } else if (key.n && append_header(&pending, (HeaderText){"Authorization", 13}, "Bearer ", key)) {
        goto fail;
    }
    if (strcmp(spec->name, "openrouter") == 0 &&
        (attribution_header(&pending, entry, "app_url", "HTTP-Referer", "https://github.com/term-llm/term-llm") ||
         attribution_header(&pending, entry, "app_title", "X-Title", "term-llm"))) goto fail;
    if (configured_headers(&pending, entry, spec)) goto fail;

    // Caller owns the framing headers and the completed list. Leave its list
    // unchanged if validation or allocation failed.
    while (*headers) headers = &(*headers)->next;
    *headers = pending;
    return 0;

fail:
    for (struct curl_slist *node = pending; node; node = node->next)
        wipe(node->data, strlen(node->data));
    curl_slist_free_all(pending);
    return -1;
}
