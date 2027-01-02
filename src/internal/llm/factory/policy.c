#include "internal/llm/factory/provider.h"
#include <arpa/inet.h>
#include <strings.h>

#define PROVIDER_POLICY_TEXT_MAX 8192
#define PROVIDER_POLICY_LIST_MAX 4096

static int alnum_ascii(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9');
}

static int identifier(const char *s, size_t max, const char *extra) {
    if (!s || !alnum_ascii((unsigned char)*s)) return 0;
    for (size_t i = 1; s[i]; ++i)
        if (i >= max || (!alnum_ascii((unsigned char)s[i]) && !strchr(extra, s[i])))
            return 0;
    return 1;
}

int provider_valid_name(const char *s) { return identifier(s, 128, "-_"); }
int provider_valid_model(const char *s) { return identifier(s, 256, "-_./:"); }

static const char *text(json_t *v) {
    const char *s = json_string_value(v);
    size_t n = json_string_length(v);
    return s && n <= PROVIDER_POLICY_TEXT_MAX && !memchr(s, 0, n) ? s : NULL;
}

static const char *field(json_t *obj, const char *key) {
    json_t *v = json_object_get(obj, key);
    return v ? text(v) : "";
}

static int enabled(json_t *entry) {
    if (entry && !json_is_object(entry)) return 0;
    json_t *v = json_object_get(entry, "enabled");
    return !v || json_is_true(v);
}

/* The entire list must be valid even when a match occurs before a bad item. */
static int model_allowed(json_t *entry, const char *model) {
    json_t *list = json_object_get(entry, "allowed_models");
    if (!list) return 1;
    if (!json_is_array(list) || json_array_size(list) > PROVIDER_POLICY_LIST_MAX) return 0;
    int match = !model || json_array_size(list) == 0;
    size_t i;
    json_t *v;
    json_array_foreach(list, i, v) {
        const char *id = text(v);
        if (!provider_valid_model(id)) return 0;
        if (model && !strcmp(id, model)) match = 1;
    }
    return match;
}

int provider_allowed(json_t *entry, const char *model) {
    return provider_valid_model(model) && enabled(entry) && model_allowed(entry, model);
}

static int space_ascii(unsigned char c) {
    return c == ' ' || (c >= '\t' && c <= '\r');
}

static const char *skip_space(const char *s) {
    while (space_ascii((unsigned char)*s)) ++s;
    return s;
}

// Width of the first UTF-8 whitespace rune recognized by Go strings.TrimSpace.
size_t provider_go_space(const unsigned char *s) {
    if (space_ascii(*s)) return 1;
    if (s[0] == 0xc2 && (s[1] == 0x85 || s[1] == 0xa0)) return 2;
    if (s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) return 3;
    if (s[0] == 0xe2 && s[1] == 0x80 &&
        ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) return 3;
    if (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) return 3;
    if (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80) return 3;
    return 0;
}

/* The public model index rejects arbitrary non-ID strings. Recognize only
 * the Go/Blood Zen aliases before applying that restriction to the configured
 * model. The Blood selector still normalizes explicit CLI model selectors. */
const char *zen_direct_config_model(const char *model) {
    if (!model || strnlen(model, 257) > 256) return NULL;
    const unsigned char *s = (const unsigned char *)model;
    size_t n;
    while ((n = provider_go_space(s))) s += n;
    for (const char *c = "bigpickle"; *c; ++c) {
        if (*c == 'p' && (*s == ' ' || *s == '_')) ++s;
        if (*c == 'i' && s[0] == 0xc4 && s[1] == 0xb0) { s += 2; continue; }
        if (*c == 'k' && s[0] == 0xe2 && s[1] == 0x84 && s[2] == 0xaa) { s += 3; continue; }
        if (*s != (unsigned char)*c && *s != (unsigned char)(*c - 'a' + 'A')) return NULL;
        ++s;
    }
    while ((n = provider_go_space(s))) s += n;
    return *s ? NULL : "big-pickle";
}

/* Structural validation only: Go owns discovery, credential resolution and
 * proxy registration. curl's URL API parses without connecting or doing DNS. */
static int proxy_url(const char *raw, int scoped) {
    char url[PROVIDER_POLICY_TEXT_MAX + 1];
    raw = skip_space(raw);
    size_t len = strlen(raw);
    while (len && space_ascii((unsigned char)raw[len - 1])) --len;
    if (!len || strcspn(raw, "?#\\") < len) return 0;
    memcpy(url, raw, len);
    url[len] = 0;
    int http = !strncasecmp(url, "http://", 7);
    int srv = !strncasecmp(url, "srv://", 6);
    if (!http && !srv && strncasecmp(url, "https://", 8)) return 0;
    const char *authority = strchr(url, ':') + 3;
    const char *path = strchr(authority, '/');
    size_t hostlen = path ? (size_t)(path - authority) : strlen(authority);
    if (!hostlen || memchr(authority, '@', hostlen)) return 0;
    if (scoped) {
        if (!path || path[1] == '\0' || strchr(path, '%')) return 0;
        const char *end = path + strlen(path);
        while (end > path && end[-1] == '/') --end;
        if (end == path) return 0;
        for (const char *p = path; p + 1 < end; ++p)
            if (p[0] == '/' && p[1] == '/') return 0;
        if (authority[hostlen - 1] == ':') return 0;
    }
    if (srv) {
        const char *end = authority + hostlen;
        const char *p = authority;
        if (*p++ != '_') return 0;
        const char *label = p;
        while (p < end && (alnum_ascii((unsigned char)*p) || *p == '-')) ++p;
        if (p == label || end - p < 7 || strncasecmp(p, "._tcp.", 6)) return 0;
        p += 6;
        while (p < end) {
            label = p;
            while (p < end && (alnum_ascii((unsigned char)*p) || *p == '-')) ++p;
            if (p == label || (p < end && *p++ != '.')) return 0;
        }
    }
    CURLU *u = curl_url();
    if (!u) return 0;
    char *host = NULL, *decoded = NULL, *port = NULL;
    int ok = 0;
    if (curl_url_set(u, CURLUPART_URL, url, CURLU_DISALLOW_USER | CURLU_PATH_AS_IS |
                    (srv ? CURLU_NON_SUPPORT_SCHEME : 0)) ||
        curl_url_get(u, CURLUPART_HOST, &host, 0) || !*host ||
        curl_url_get(u, CURLUPART_PATH, &decoded, CURLU_URLDECODE)) goto done;
    if (scoped && !curl_url_get(u, CURLUPART_PORT, &port, 0) && !strcmp(port, "0")) goto done;
    if (http) {
        /* Check the raw host: curl canonicalizes integer/octal/short IPv4. */
        const char *p = authority, *end = p + hostlen;
        int v6 = *p == '[';
        if (v6) {
            ++p;
            end = memchr(p, ']', hostlen - 1);
            if (!end) goto done;
        } else {
            const char *colon = memchr(p, ':', hostlen);
            if (colon) end = colon;
        }
        char ip[INET6_ADDRSTRLEN];
        size_t n = (size_t)(end - p);
        if (!n || n >= sizeof ip) goto done;
        memcpy(ip, p, n);
        ip[n] = 0;
        struct in_addr a4;
        struct in6_addr a6;
        if (v6) {
            if (inet_pton(AF_INET6, ip, &a6) != 1 ||
                !(IN6_IS_ADDR_LOOPBACK(&a6) ||
                  (IN6_IS_ADDR_V4MAPPED(&a6) && a6.s6_addr[12] == 127))) goto done;
        } else if (strcmp(ip, "localhost") &&
                   (inet_pton(AF_INET, ip, &a4) != 1 || (ntohl(a4.s_addr) >> 24) != 127)) goto done;
    }
    for (const char *p = decoded; *p;) {
        const char *end = p + strcspn(p, "/");
        size_t n = (size_t)(end - p);
        if ((n == 1 && p[0] == '.') || (n == 2 && p[0] == '.' && p[1] == '.') ||
            memchr(p, '\\', n)) goto done;
        p = *end ? end + 1 : end;
    }
    ok = 1;
done:
    curl_free(host);
    curl_free(decoded);
    curl_free(port);
    curl_url_cleanup(u);
    return ok;
}

static int ref_kind(const char *raw, int credential) {
    if (!raw || strstr(raw, "$(")) return -1;  /* No shell-backed resolution. */
    for (const unsigned char *p = (const unsigned char *)raw; *p; ++p)
        if ((*p < 0x20 && *p != '\t') || *p == 0x7f) return -1;
    const char *s = skip_space(raw);
    if (!strncmp(s, "op://", 5) || !strncmp(s, "file://", 7) ||
        !strncmp(s, "srv://", 6)) return 1;
    if ((credential && strstr(s, "://")) || !strncasecmp(s, "op://", 5) ||
        !strncasecmp(s, "file://", 7) || !strncasecmp(s, "srv://", 6)) return -1;
    return strchr(s, '$') != NULL;  /* Go expands configured environment references. */
}

static int token_ok(const char *s, int scoped) {
    int kind = ref_kind(s, 1);
    if (kind) return kind > 0;
    s = skip_space(s);
    size_t n = strlen(s);
    while (n && space_ascii((unsigned char)s[n - 1])) --n;
    if (n < 16 || (scoped && !strncmp(s, "admin_", 6))) return 0;
    for (size_t i = 0; i < n; ++i)
        if (space_ascii((unsigned char)s[i])) return 0;
    return 1;
}

static int has(json_t *list, const char *name) {
    size_t i;
    json_t *v;
    json_array_foreach(list, i, v) {
        const char *s = text(v);
        if (s && !strcmp(s, name)) return 1;
    }
    return 0;
}

static int opencode_part(const char *name) {
    return !strcmp(name, "opencode-go-messages") || !strcmp(name, "opencode-go-gemini");
}

static int scalar_type_ambiguous(const char *s) {
    /* provider_yaml preserves scalar spelling, but Go requires actual strings in
     * proxy.providers. Let Go distinguish quoted names from YAML primitives. */
    static const char *const words[] = {"true", "false", "null", "yes", "no", "on", "off", "y", "n", NULL};
    if (*s >= '0' && *s <= '9') return 1;
    for (size_t i = 0; words[i]; ++i)
        if (!strcasecmp(s, words[i])) return 1;
    return 0;
}

/* Return 1 if Go must validate an unfamiliar selector or scalar type. */
static int selections(json_t *list, json_t *providers, int direct) {
    if (!list) return 0;
    if (!json_is_array(list) || json_array_size(list) > PROVIDER_POLICY_LIST_MAX) return -1;
    json_t *seen = json_object();
    if (!seen) return -1;
    int state = 0;
    size_t i;
    json_t *v;
    json_array_foreach(list, i, v) {
        const char *s = text(v);
        if (!s) { state = -1; break; }
        int mcp = !strncmp(s, "mcp:", 4);
        if (!(mcp ? identifier(s + 4, 64, "-_") : provider_valid_name(s)) ||
            (opencode_part(s) && (!direct || !has(list, "opencode-go"))) ||
            json_object_get(seen, s) || json_object_set_new(seen, s, json_true())) {
            state = -1;
            break;
        }
        if (scalar_type_ambiguous(s) ||
            (!mcp && !provider_spec(s) && !json_object_get(providers, s))) state = 1;
    }
    json_decref(seen);
    return state;
}

static int keys_are(json_t *object, const char *const *known) {
    if (!json_is_object(object)) return 0;
    const char *key;
    json_t *v;
    json_object_foreach(object, key, v) {
        (void)v;
        // Chooses another provider after a refusal; never changes this one.
        if (!strcmp(key, "on_refusal")) continue;
        size_t i = 0;
        while (known[i] && strcmp(key, known[i])) ++i;
        if (!known[i]) return 0;
    }
    return 1;
}

static const ProviderSpec *entry_spec(json_t *entry, const char *name) {
    if (entry && !json_is_object(entry)) return NULL;
    const char *type = field(entry, "type");
    if (!type) return NULL;
    if (*type) return provider_spec(type);
    if (strcmp(name, "openai_compatible")) {
        const ProviderSpec *builtin = provider_spec(name);
        if (builtin) return builtin;
    }
    return entry ? provider_spec("openai_compatible") : NULL;
}

static int proxy_route(json_t *root, json_t *providers, const char *name) {
    static const char *const global_keys[] = {"url", "token", "tag", "providers", "direct", NULL};
    static const char *const scoped_keys[] = {"url", "token", NULL};
    json_t *proxy = json_object_get(root, "proxy");
    if (proxy && !keys_are(proxy, global_keys)) return -1;
    const char *url = field(proxy, "url"), *token = field(proxy, "token"), *tag = field(proxy, "tag");
    if (!url || !token || !tag || (*tag && !identifier(tag, 64, "._-"))) return -1;
    json_t *list = json_object_get(proxy, "providers"), *direct = json_object_get(proxy, "direct");
    int allow_state = selections(list, providers, 0), direct_state = selections(direct, providers, 1);
    if (allow_state < 0 || direct_state < 0 || (list && json_array_size(direct))) return -1;
    if (!*url && (*token || json_array_size(list) || json_array_size(direct))) return -1;
    if (*url && !proxy_url(url, 0)) return -1;
    int active = *url && (!list || json_array_size(list));
    if (active && !token_ok(token, 0)) return -1;

    int scoped = 0;
    const char *key;
    json_t *entry;
    json_object_foreach(providers, key, entry) {
        json_t *own = json_object_get(entry, "proxy");
        if (!own) continue;
        const ProviderSpec *spec = entry_spec(entry, key);
        if (!spec || strcmp(spec->name, "claude-bin") || !keys_are(own, scoped_keys) ||
            (!list && *url) || has(list, key)) return -1;
        const char *own_url = field(own, "url");
        if (!own_url || !proxy_url(own_url, 1) || !token_ok(field(own, "token"), 1)) return -1;
        if (!strcmp(name, key)) scoped = 1;
    }
    if (scoped || !active) return scoped;
    /* Grok's canonical inference companion shares the parent's selection.
     * Unfamiliar selectors may be discovered integrations; leave them to Go. */
    int grok_bin = !strcmp(name, "grok-bin");
    if (allow_state || direct_state) return 1;
    if (list) return has(list, name) || (grok_bin && has(list, "grok"));
    return !(has(direct, name) || (grok_bin && has(direct, "grok")));
}

/* An SDK request alone does not imply delegation: agy and claude run locally.
 * Match Go's explicit [] (none), allowlist, and proxy.direct exceptions.
 * The SDK must independently resolve the same route, never silently switch. */
int provider_cli_delegated(json_t *root, const char *name) {
    json_t *proxy = json_object_get(root, "proxy");
    const char *url = field(proxy, "url");
    if (!url || !*url) return 0;
    json_t *providers = json_object_get(proxy, "providers");
    return providers ? has(providers, name) : !has(json_object_get(proxy, "direct"), name);
}

// Called only after provider_uses_sdk validated this snapshot. A named selection
// must not borrow a different provider's scope through the SDK catch-all.
static int opencode_delegated(json_t *root) {
    json_t *proxy=json_object_get(root,"proxy");
    const char *url=field(proxy,"url");
    if(!url || !*url)return 0;
    json_t *providers=json_object_get(proxy,"providers");
    return providers ? has(providers,"opencode-go") : !has(json_object_get(proxy,"direct"),"opencode-go");
}

static int header_policy(json_t *entry) {
    json_t *headers = json_object_get(entry, "headers");
    if (!headers) return 0;
    if (!json_is_object(headers) || json_object_size(headers) > 64) return -1;
    int sdk = 0;
    const char *key;
    json_t *v;
    json_object_foreach(headers, key, v) {
        if (!*key || strlen(key) > 128) return -1;
        for (const unsigned char *p = (const unsigned char *)key; *p; ++p)
            if (!alnum_ascii(*p) && !strchr("!#$%&'*+-.^_`|~", *p)) return -1;
        int ref = ref_kind(text(v), 0);
        if (ref < 0) return -1;
        sdk |= ref;
    }
    return sdk;
}

// Keep the SDK path for non-native credential resolvers and proxy
// features. This choice is made before opening any file or network request.
int provider_oc_mode(json_t *root, json_t *entry) {
    if (opencode_delegated(root)) {
        json_t *proxy = json_object_get(root, "proxy");
        const char *url = field(proxy, "url"), *key = field(proxy, "token");
        if (*field(proxy, "tag") || !strncmp(url, "srv://", 6) ||
            (ref_kind(key, 1) && strncmp(key, "file:///", 8))) return 2;
        return 1;
    }
    if (ref_kind(field(entry, "api_key"), 1) || ref_kind(field(entry, "base_url"), 0) ||
        *field(entry, "url") || header_policy(entry)) return 2;
    return 0;
}

/* The Go loader can touch more than the selected entry, including proxy
 * tokens and its default provider. Never pass shell substitutions to it. */
static int command_reference(json_t *value, unsigned depth) {
    if (depth > 64) return 1;
    const char *s = json_string_value(value);
    if (s) return memchr(s, 0, json_string_length(value)) != NULL || strstr(s, "$(") != NULL;
    const char *key;
    json_t *child;
    json_object_foreach(value, key, child) {
        (void)key;
        if (command_reference(child, depth + 1)) return 1;
    }
    size_t i;
    json_array_foreach(value, i, child)
        if (command_reference(child, depth + 1)) return 1;
    return 0;
}

static const ProviderSpec *named_direct_candidate(json_t *root, const char *name);

/* Extra variables for a native CLI child: plain values and $VAR references. */
static int env_policy(json_t *env) {
    if (!env) return 1;
    if (!json_is_object(env) || json_object_size(env) > 64) return 0;
    const char *key;
    json_t *v;
    json_object_foreach(env, key, v) {
        if (!*key || (*key >= '0' && *key <= '9')) return 0;
        for (const char *p = key; *p; ++p)
            if (!alnum_ascii((unsigned char)*p) && *p != '_') return 0;
        if (!text(v) || ref_kind(text(v), 0) < 0) return 0;
    }
    return 1;
}

int provider_uses_sdk(json_t *root, const char *name) {
    if (!json_is_object(root) || !provider_valid_name(name)) return -1;
    json_t *providers = json_object_get(root, "providers");
    if (providers && !json_is_object(providers)) return -1;
    json_t *entry = json_object_get(providers, name);
    const ProviderSpec *spec = entry_spec(entry, name);
    if (!spec || !enabled(entry) || !model_allowed(entry, NULL)) return -1;
    const char *mode = field(root, "provider_discovery");
    if (!mode || (*mode && strcmp(mode, "auto") && strcmp(mode, "env") && strcmp(mode, "config")) ||
        (!entry && !strcmp(mode, "config"))) return -1;
    const char *key;
    json_t *v;
    json_object_foreach(root, key, v) {
        (void)v;
        if (!strncmp(key, "proxy.", 6) || !strncmp(key, "providers.", 10)) return -1;
    }
    json_object_foreach(providers, key, v) {
        (void)v;
        if (strchr(key, '.')) return -1;
    }
    json_object_foreach(entry, key, v) {
        (void)v;
        if (strchr(key, '.')) return -1;
    }
    int sdk = proxy_route(root, providers, name);
    if (sdk < 0) return -1;
    sdk |= !strcmp(spec->wire, "sdk");
    const char *credentials = field(entry, "credentials");
    if (!credentials) return -1;
    if (*credentials && strcmp(credentials, "api_key")) {
        if (strcmp(spec->name, "anthropic") || strcmp(credentials, "claude")) return -1;
        sdk = 1;
    }
    const char *model = field(entry, "model");
    if (!model) return -1;
    if (*model && !provider_valid_model(model) &&
        (!zen_direct_config_model(model) || strcmp(spec->name, "zen") ||
         (!zen_canonical_direct(root, name) && !named_direct_candidate(root, name)))) return -1;
    static const char *const expandable[] = {"api_key", "base_url", "url", "app_url", "app_title", NULL};
    for (size_t i = 0; expandable[i]; ++i) {
        int ref = ref_kind(field(entry, expandable[i]), i == 0);
        if (ref < 0) return -1;
        sdk |= ref;
    }
    int headers = header_policy(entry);
    if (headers < 0) return -1;
    sdk |= headers;
    json_t *websocket = json_object_get(entry, "use_websocket");
    if (websocket && !json_is_boolean(websocket)) return -1;
    if (json_is_true(websocket)) {
        if (strcmp(spec->wire, "responses") && strcmp(spec->wire, "chatgpt")) return -1;
        sdk = 1;
    }
    json_t *hooks = json_object_get(entry, "enable_hooks");
    json_t *env = json_object_get(entry, "env");
    if (!strcmp(spec->name, "claude-bin")) {
        json_t *summaries = json_object_get(entry, "thinking_summaries");
        if ((hooks && !json_is_boolean(hooks)) || (summaries && !json_is_boolean(summaries)) || !env_policy(env))
            return -1;
    } else if ((hooks && !json_is_false(hooks)) || (env && (!json_is_object(env) || json_object_size(env))))
        return -1;
    if (sdk && command_reference(root, 0)) return -1;
    return sdk;
}

static int custom_opencode_root(const char *base) {
    if (!base) return 0;
    const char *authority = !strncmp(base, "https://", 8) ? base + 8 :
                            !strncmp(base, "http://", 7) ? base + 7 : NULL;
    if (!authority) return 0;
    // Exclude the stock gateway and its subdomains. provider_endpoint also
    // validates the full URL, including its authority and path.
    size_t host_len = strcspn(authority, ":/");
    while (host_len && authority[host_len - 1] == '.') --host_len;
    static const char stock[] = "opencode.ai";
    size_t n = sizeof stock - 1;
    return !(host_len >= n && !strncasecmp(authority + host_len - n, stock, n) &&
             (host_len == n || authority[host_len - n - 1] == '.'));
}

static int unscoped_custom_root(json_t *root, json_t *entry) {
    // A configured active scope may register a mount overlapping the explicit
    // base, even when the local provider name is outside its allowlist.
    json_t *proxy = json_object_get(root, "proxy");
    json_t *providers = json_object_get(proxy, "providers");
    const char *url = field(proxy, "url");
    if (!url || (*url && (!json_is_array(providers) || json_array_size(providers)))) return 0;
    const char *name;
    json_t *value;
    json_object_foreach(json_object_get(root, "providers"), name, value) {
        if (json_object_get(value, "proxy")) return 0;
    }
    return custom_opencode_root(field(entry, "base_url"));
}

static int scalar_models(json_t *entry) {
    // Scalar models are autocomplete metadata, never grants or aliases.
    // Structured model configuration (which can change inference) stays with Go.
    json_t *models = json_object_get(entry, "models"), *item;
    if (models && (!json_is_array(models) || json_array_size(models) > PROVIDER_POLICY_LIST_MAX)) return 0;
    size_t i;
    json_array_foreach(models, i, item)
        if (!provider_valid_model(text(item))) return 0;
    return 1;
}

/* Only a verified, explicit custom API root can suppress Go's public
 * metadata. Classify after provider_uses_sdk validation; this is not a grant. */
static int opencode_direct_config(json_t *root, json_t *entry, int named) {
    static const char *const keys[] = {
        "type", "enabled", "api_key", "credentials", "base_url", "headers",
        "model", "fast_model", "models", "allowed_models", NULL
    };
    static const char *const reserved[] = {
        "anthropic-version", "x-goog-user-project", "x-goog-api-client",
        "openai-beta", "origin", "session-id", "session_id", NULL
    };
    if (!keys_are(entry, keys) || provider_oc_mode(root, entry) != 0) return 0;
    if (json_object_get(entry, "models") && (!named || !scalar_models(entry))) return 0;
    // As with direct Zen, leave ambiguous YAML scalars to the Go loader.
    const char *key = field(entry, "api_key"), *fast = field(entry, "fast_model");
    if (!key || scalar_type_ambiguous(skip_space(key)) || !strcmp(skip_space(key), "~") ||
        !fast || (*fast && !provider_valid_model(fast))) return 0;
    const char *name;
    json_t *value;
    // Use native header validation as well; these additional names are reserved
    // by Go across all OpenCode protocols, not just by the native Chat codec.
    json_object_foreach(json_object_get(entry, "headers"), name, value) {
        for (size_t i = 0; reserved[i]; ++i)
            if (!strcasecmp(name, reserved[i])) return 0;
    }
    return 1;
}

int opencode_live_direct(json_t *root, json_t *entry) {
    return unscoped_custom_root(root, entry) && opencode_direct_config(root, entry, 0);
}

/* Go decodes URL escapes and cleans file paths; the existing native resolver
 * opens the literal path. Only opt in when those spellings select the same path. */
static int proxy_literal_file_ref(const char *s) {
    if (strncmp(s, "file:///", 8)) return 0;
    const char *part = s + 8;
    for (const char *p = part; ; ++p) {
        unsigned char c = (unsigned char)*p;
        if (c == '/' || !c) {
            size_t n = (size_t)(p - part);
            if (!n || (n == 1 && part[0] == '.') ||
                (n == 2 && part[0] == '.' && part[1] == '.')) return 0;
            if (!c) return 1;
            part = p + 1;
        } else if (!alnum_ascii(c) && !strchr("-._~", c)) return 0;
    }
}

/* Shared startup-scoped configuration subset. Go replaces local base,
 * key and headers with the discovered binding (bindProxyProvider). Neither
 * the canonical nor a named path reads those fields for proxy transport. */
static int opencode_scoped_config(json_t *root, json_t *entry) {
    static const char *const keys[] = {
        "type", "enabled", "api_key", "credentials", "base_url", "headers",
        "model", "fast_model", "models", "allowed_models", NULL
    };
    if ((entry && !keys_are(entry, keys)) || header_policy(entry)) return 0;
    json_t *proxy = json_object_get(root, "proxy"), *providers = json_object_get(root, "providers");
    if (selections(json_object_get(proxy, "providers"), providers, 0) ||
        selections(json_object_get(proxy, "direct"), providers, 1)) return 0;
    const char *url = field(proxy, "url"), *token = field(proxy, "token"), *tag = field(proxy, "tag");
    if (!url || !tag || !strncasecmp(skip_space(url), "srv://", 6)) return 0;
    // Leave type-ambiguous YAML tag scalars to Go's weak string decoder.
    if (*tag && scalar_type_ambiguous(tag)) return 0;
    int ref = ref_kind(token, 1);
    if (ref && (ref < 0 || strncmp(url, "https://", 8) || !proxy_literal_file_ref(token))) return 0;
    const char *fast = field(entry, "fast_model");
    if (!fast || (*fast && !provider_valid_model(fast))) return 0;
    return scalar_models(entry);
}

/* Keep the canonical launch gate separate from named identity. The legacy
 * classifier still governs pins, listing and rebinding. */
int opencode_scoped_eligible(json_t *root, json_t *entry) {
    return opencode_delegated(root) && opencode_scoped_config(root, entry);
}

const ProviderSpec *opencode_named_scoped_spec(json_t *root, const char *name) {
    if (!provider_valid_name(name) || provider_spec(name) || opencode_part(name)) return NULL;
    size_t len = strlen(name);
    // Go validates discovery IDs independently of YAML key syntax. Its loader
    // folds YAML map keys but discovery and proxy selectors remain exact.
    if (len > 64 || strpbrk(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZ") ||
        (len >= 4 && !strcmp(name + len - 4, "-bin"))) return NULL;
    json_t *entry = provider_entry(root, name);
    const char *type = field(entry, "type");
    if (!entry || !type || strcmp(type, "opencode-go")) return NULL;

    json_t *proxy = json_object_get(root, "proxy");
    const char *url = field(proxy, "url");
    json_t *list = json_object_get(proxy, "providers");
    json_t *direct = json_object_get(proxy, "direct");
    // Go selects advertised provider IDs, then excludes both direct IDs and
    // direct route profiles. Selecting the canonical profile is not a grant
    // for a custom name, even when the types match.
    if (!url || !*url || (list && !has(list, name)) ||
        has(direct, name) || has(direct, "opencode-go")) return NULL;
    if (provider_uses_sdk(root, name) != 1 || !opencode_scoped_config(root, entry)) return NULL;
    return provider_spec(type);
}

const ProviderSpec *opencode_scoped_list_spec(json_t *root, const char *name) {
    // Do not opt the special debug selector or Go's retired selector in.
    if (!name || !strcmp(name, "debug") || !strcmp(name, "gemini-cli")) return NULL;
    const ProviderSpec *spec = opencode_named_scoped_spec(root, name);
    if (!spec) return NULL;
    // Keep Go-valid roots that the native transfer cannot represent (for
    // example, paths with repeated trailing slashes) on the SDK before
    // opening discovery. Never normalize a base into a different mount.
    return img_valid_root(field(json_object_get(root, "proxy"), "url")) ? spec : NULL;
}

/* Classification only, not selection validation. Keep the SDK wire in the
 * registry: only a validated foreground request opts into native Zen.
 * Go's Zen factory uses the API root and an API key, and does not consume an
 * exact chat URL. Do not let the native compatible path reinterpret one. */
static int zen_direct_config(json_t *root, const char *name) {
    static const char *const direct_keys[] = {
        "type", "enabled", "base_url", "api_key", "credentials", "headers",
        "model", "fast_model", "models", "allowed_models", NULL
    };
    json_t *entry = provider_entry(root, name);
    const ProviderSpec *spec = entry_spec(entry, name);
    if (!spec || strcmp(spec->name, "zen") || (entry && !keys_are(entry, direct_keys))) return 0;

    json_t *proxy = json_object_get(root, "proxy");
    const char *proxy_base = field(proxy, "url");
    json_t *selected = json_object_get(proxy, "providers");
    // An active nonempty allowlist can also select discovered route aliases;
    // absence of the local name in that list does not prove a direct route.
    if (!proxy_base || (*proxy_base &&
        !(selected ? json_array_size(selected) == 0 : has(json_object_get(proxy, "direct"), name))))
        return 0;
    if (proxy_route(root, json_object_get(root, "providers"), name) != 0) return 0;

    const char *base = field(entry, "base_url"), *key = field(entry, "api_key");
    if (ref_kind(base, 0) != 0 || ref_kind(key, 1) != 0 || header_policy(entry) != 0) return 0;
    // The YAML projection does not distinguish quoted strings from implicit
    // scalars; leave ambiguous credential spellings to the Go loader.
    if (scalar_type_ambiguous(skip_space(key)) || !strcmp(skip_space(key), "~")) return 0;
    // Missing explicit credentials use the Zen registry's ZEN_API_KEY in
    // provider_headers, just as Go does. Scopes and credential resolution don't
    // change if preparing or running the native transport fails.
    const char *fast = field(entry, "fast_model");
    if (!fast || (*fast && !provider_valid_model(fast))) return 0;
    return scalar_models(entry);
}

int zen_canonical_direct(json_t *root, const char *name) {
    return name && !strcmp(name, "zen") && zen_direct_config(root, name);
}

// Identify an ordinary, newly named provider from its own explicit block.
// Even a proxy allowlist that omits this name can register another binding
// with the same API root. Delegate those configurations to the SDK instead
// of assuming the custom base proves an independent direct connection.
static const ProviderSpec *named_direct_candidate(json_t *root, const char *name) {
    if (!provider_valid_name(name) || provider_spec(name) || opencode_part(name)) return NULL;
    size_t len = strlen(name);
    if (len >= 4 && !strcmp(name + len - 4, "-bin")) return NULL;
    json_t *entry = provider_entry(root, name);
    const char *type = field(entry, "type");
    if (!entry || !type || (strcmp(type, "zen") && strcmp(type, "opencode-go"))) return NULL;
    if (!unscoped_custom_root(root, entry)) return NULL;
    if (!strcmp(type, "zen")) {
        if (!zen_direct_config(root, name)) return NULL;
    } else if (!opencode_direct_config(root, entry, 1)) return NULL;

    const ProviderSpec *spec = provider_spec(type);
    ProviderSpec chat = *spec;
    chat.wire = "chat";
    char *endpoint = provider_endpoint(&chat, entry, "", 1);
    if (!endpoint) return NULL;
    free(endpoint);
    return spec;
}

const ProviderSpec *named_direct_spec(json_t *root, const char *name) {
    const ProviderSpec *spec = named_direct_candidate(root, name);
    return spec && provider_uses_sdk(root, name) == 1 ? spec : NULL;
}

// Keep new named opt-ins narrower than the legacy scoped codecs. In particular,
// a proxy integration ID is not a new inference alias, even where it has no
// entry in the inference registry (proxyprofile.All and ReservedAlias in Go).
static int scoped_custom_alias(const char *name) {
    static const char *const reserved[] = {
        "chatgpt-backend", "chatgpt-openai", "gemini-live", "openai-compatible",
        "cursor-bin-agent", "cursor-bin-repo", "elevenlabs", "flux", "jina",
        "jina-reader", "voyage", "openai-embeddings", "typesafe", "openai-decisions",
        "cloudflare", "cloudflare-clef", "mistral", "exa", "exa-mcp", "brave",
        "tavily", "perplexity", "parallel", "youcom", "keenable", "sofya", NULL
    };
    size_t n = strlen(name);
    if (strpbrk(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZ") || scalar_type_ambiguous(name) ||
        (n >= 4 && !strcmp(name + n - 4, "-bin"))) return 0;
    for (size_t i = 0; reserved[i]; ++i)
        if (!strcmp(name, reserved[i])) return 0;
    return 1;
}

/* Only the exact configured name contributes type provenance. Discovery can
 * confirm it, but must not promote an untyped alias to a scoped codec. */
const char *delegated_scoped_kind(json_t *root, const char *name) {
    // Go reserves debug for an internal provider and rejects gemini-cli.
    if (!identifier(name, 64, "-_") || opencode_part(name) ||
        !strcmp(name, "debug") || !strcmp(name, "gemini-cli")) return NULL;
    json_t *entry = provider_entry(root, name);
    const ProviderSpec *spec = entry_spec(entry, name);
    const char *explicit_type = field(entry, "type");
    if (!spec) return NULL;
    if (!strcmp(spec->name, "openai") || !strcmp(spec->name, "zen")) {
        // Keep canonical startup, catalog and live rebind unchanged.
        return !provider_spec(name) && explicit_type && !strcmp(explicit_type, spec->name) &&
               scoped_custom_alias(name) ? spec->name : NULL;
    }
    if (strcmp(spec->name, "grok") && strcmp(spec->name, "copilot") &&
        strcmp(spec->name, "bedrock")) return NULL;
    if (!strcmp(name, spec->name)) return spec->name;
    return !provider_spec(name) && explicit_type && !strcmp(explicit_type, spec->name) ? spec->name : NULL;
}

static int scoped_proxy_config_valid(json_t *root);

// Only features implemented by the existing native Responses HTTP path.
// No selector means catalog: it needs no launch model. For inference the
// caller also checks foreground state, the exact alias and the launch model.
int openai_scoped_config(json_t *root, json_t *entry, const char *model) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", "use_websocket",
        "use_previous_response_id", "request_encrypted_reasoning", NULL
    };
    if (!keys_are(entry, keys) || header_policy(entry) || !scalar_models(entry) ||
        ref_kind(field(entry, "api_key"), 1) || ref_kind(field(entry, "base_url"), 0) ||
        !scoped_proxy_config_valid(root)) return 0;
    const char *fast = field(entry, "fast_model");
    const char *configured = field(entry, "model");
    if (!fast || (*fast && !provider_valid_model(fast)) || !configured ||
        (*configured && (!provider_valid_model(configured) || scalar_type_ambiguous(configured)))) return 0;
    json_t *websocket = json_object_get(entry, "use_websocket");
    json_t *previous = json_object_get(entry, "use_previous_response_id");
    json_t *encrypted = json_object_get(entry, "request_encrypted_reasoning");
    if ((websocket && !json_is_false(websocket)) || (previous && !json_is_false(previous)) ||
        (encrypted && !json_is_boolean(encrypted))) return 0;
    json_t *item;
    size_t i;
    json_array_foreach(json_object_get(entry, "allowed_models"), i, item) {
        const char *id = text(item);
        if (!id || scalar_type_ambiguous(id)) return 0;
    }
    return !model || (strcmp(model, "fast") && provider_allowed(entry, model));
}

// Go replaces the selected block's direct base, credentials and headers.
// Leave mappings, provider-local proxy settings and credential resolvers to
// the SDK. Missing a configured model is valid for a live catalog.
static int zen_scoped_config(json_t *root, json_t *entry) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", NULL
    };
    if (!keys_are(entry, keys) || header_policy(entry) || !scalar_models(entry) ||
        ref_kind(field(entry, "api_key"), 1) || ref_kind(field(entry, "base_url"), 0) ||
        !scoped_proxy_config_valid(root)) return 0;
    const char *fast = field(entry, "fast_model");
    const char *model = field(entry, "model");
    if (!fast || (*fast && !provider_valid_model(fast)) || !model ||
        (*model && (scalar_type_ambiguous(model) || !provider_valid_model(model)))) return 0;
    json_t *item;
    size_t i;
    json_array_foreach(json_object_get(entry, "allowed_models"), i, item) {
        const char *id = text(item);
        if (!id || scalar_type_ambiguous(id)) return 0;
    }
    return 1;
}

/* Classify only the already-validated choose() snapshot. proxy_route() also
 * returns SDK for unrelated selectors that Go must resolve; that does not
 * establish delegation for this provider. Match the exact selection here. */
static int scoped_mode(json_t *root, const char *name) {
    static const char *const canonical[] = {
        "openrouter", "xai", "venice", "nearai", "sambanova", "obscurify",
        "openai", "anthropic", "gemini", "vllm", "zen", "chatgpt", "grok", "copilot", NULL
    };
    if (!json_is_object(root) || !provider_valid_name(name)) return -1;
    json_t *entry = provider_entry(root, name);
    const ProviderSpec *spec = entry_spec(entry, name);
    if (!spec) return -1;
    int named = entry && !provider_spec(name) && !strcmp(spec->name, "openai_compatible");
    const char *scoped_kind = delegated_scoped_kind(root, name);
    if (!named && !scoped_kind) {
        if (strcmp(spec->name, name)) return 0;
        size_t i = 0;
        while (canonical[i] && strcmp(name, canonical[i])) ++i;
        if (!canonical[i]) return 0;
    }

    json_t *proxy = json_object_get(root, "proxy");
    const char *url = field(proxy, "url"), *tag = field(proxy, "tag");
    const char *token = field(proxy, "token");
    if (!url || !tag || !token) return -1;
    if (!*url || json_object_get(entry, "proxy")) return 0;
    json_t *list = json_object_get(proxy, "providers");
    json_t *direct = json_object_get(proxy, "direct");
    if (list ? !has(list, name) : has(direct, name)) return 0;
    /* Go also honors the route profile as a direct exception. The profile
     * is never an allowlist shortcut for a named provider. */
    if ((named && has(direct, "openai-compatible")) ||
        (scoped_kind && has(direct, scoped_kind))) return 0;
    if ((list && scalar_type_ambiguous(name)) ||
        !strncasecmp(skip_space(url), "srv://", 6)) return 0;
    // Named catalogs use the same configuration admission as named inference.
    // Do not tighten the older canonical catalog behavior.
    if (scoped_kind && !strcmp(scoped_kind, "openai")) {
        if (!img_valid_root(url) || !openai_scoped_config(root, entry, NULL)) return 0;
    } else if (scoped_kind && !strcmp(scoped_kind, "zen")) {
        if (!img_valid_root(url) || !zen_scoped_config(root, entry)) return 0;
    } else if (scoped_kind && strcmp(name, scoped_kind) && !scoped_proxy_config_valid(root)) return 0;

    int ref = ref_kind(token, 1);
    if (ref < 0 || !token_ok(token, 0)) return -1;
    if (ref) {
        if (strncmp(token, "file:///", 8) || strpbrk(token + 8, "#?$")) return 0;
        if (!token[8] || strpbrk(token + 8, "\t\r\n")) return -1;
    }
    /* Delegation overrides base_url, API keys, and headers. Go separately
     * gates exact compatible/vLLM chat URLs rather than rebasing them. */
    const char *endpoint = field(entry, "url");
    if (!endpoint || ((named || !strcmp(name, "vllm")) && *skip_space(endpoint))) return -1;
    return 1;
}

// Scoped inference uses the literal caller token path it already supported.
// provider_yaml drops scalar styles; defer ambiguous tag spellings to Go rather
// than risk attributing a request to a different label (e.g. true -> "1").
static int scoped_proxy_config_valid(json_t *root) {
    json_t *proxy = json_object_get(root, "proxy"), *providers = json_object_get(root, "providers");
    const char *tag = field(proxy, "tag");
    return proxy && tag && !(*tag && scalar_type_ambiguous(tag)) &&
           !ref_kind(field(proxy, "token"), 1) &&
           !selections(json_object_get(proxy, "providers"), providers, 0) &&
           !selections(json_object_get(proxy, "direct"), providers, 1);
}

// Keep Bedrock out of generic inference, listing and live rebind. Its only
// native entry point is the preflighted foreground Bedrock adapter.
int provider_delegated_mode(json_t *root, const char *name) {
    const char *kind = delegated_scoped_kind(root, name);
    return kind && !strcmp(kind, "bedrock") ? 0 : scoped_mode(root, name);
}

int zen_named_scoped(json_t *root, const char *name) {
    const char *kind = delegated_scoped_kind(root, name);
    return kind && !strcmp(kind, "zen") && scoped_mode(root, name) == 1 &&
           provider_uses_sdk(root, name) == 1;
}

int bedrock_responses_scoped_config(json_t *root, const char *name, const char *selector) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "model_map", "region", "base_url", "api_key", "credentials", "headers", NULL
    };
    json_t *entry = provider_entry(root, name);
    if (!keys_are(entry, keys) || header_policy(entry) || !scalar_models(entry) ||
        !*selector || !strcmp(selector, "fast") || scalar_type_ambiguous(name) ||
        ref_kind(field(entry, "api_key"), 1) || ref_kind(field(entry, "base_url"), 0)) return 0;
    const char *fast = field(entry, "fast_model"), *region = field(entry, "region");
    return fast && (!*fast || provider_valid_model(fast)) && region && (!*region || identifier(region,64,"-")) &&
           scoped_proxy_config_valid(root) && scoped_mode(root, name) == 1;
}

#include "internal/llm/providers/responsesproviders/grok/route_policy.inc"

// Startup-only Copilot inference, after choose() and before discovery. Leave
// model mappings, custom routing and credential resolvers with the SDK. Go
// replaces static local endpoint/key/headers with the delegated binding.
int copilot_config(json_t *root, json_t *entry, const char *model) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", NULL
    };
    if (!keys_are(entry, keys) || header_policy(entry) || !strcmp(model, "fast") ||
        ref_kind(field(entry, "api_key"), 1) || ref_kind(field(entry, "base_url"), 0)) return 0;
    if (!scoped_proxy_config_valid(root)) return 0;
    const char *fast = field(entry, "fast_model");
    if (!fast || (*fast && !provider_valid_model(fast))) return 0;
    json_t *models = json_object_get(entry, "models"), *item;
    if (models && (!json_is_array(models) || json_array_size(models) > PROVIDER_POLICY_LIST_MAX)) return 0;
    size_t i;
    json_array_foreach(models, i, item) if (!provider_valid_model(text(item))) return 0;
    return 1;
}
