#include "internal/llm/factory/provider.h"
#include <strings.h>

static const char *agy_text(json_t *value) {
    const char *s = json_string_value(value);
    return s && !memchr(s, 0, json_string_length(value)) ? s : NULL;
}

static int blank(const char *s) { return s && s[strspn(s, " \t\n\r\f\v")] == '\0'; }

static int key_in(const char *key, const char *const *keys) {
    for (; *keys; ++keys)
        if (!strcmp(key, *keys))
            return 1;
    return 0;
}

/* Before proxy setup can replace the provider fields, validate the original
 * normalized provider_yaml entry. Empty defaults are harmless; never consult them
 * for an endpoint or credentials. The caller verifies the canonical provider
 * name and owns scoped binding authorization. */
int acp_guard(json_t *root, const char *model, int delegated) {
    static const char *const efforts[] = {"low", "medium", "high", "xhigh", "max", NULL};
    static const char *const blank_fields[] = {
        "api_key", "url",    "credentials",    "access_key_id", "secret_access_key", "session_token",
        "profile", "region", "management_key", "app_url",       "app_title",         NULL};
    static const char *const forbidden[] = {"proxy",
                                            "proxy_binding",
                                            "proxy_bills",
                                            "proxy_route_missing",
                                            "resolved_api_key",
                                            "resolved_url",
                                            NULL};
    const char *trace = getenv("TERM_LLM_CLI_WIRE_TRACE");
    if ((trace && !blank(trace)) || !json_is_object(root) || !provider_valid_model(model) ||
        (delegated != 0 && delegated != 1) || delegated != provider_cli_delegated(root, "agy-bin"))
        return 0;
    for (size_t i = 0; efforts[i]; ++i)
        if (!strcasecmp(model, efforts[i]))
            return 0;

    const char *key;
    json_t *value;
    json_object_foreach(root, key, value) {
        if (!strncmp(key, "providers.", 10) || !strncmp(key, "proxy.", 6))
            return 0;
    }
    json_t *providers = json_object_get(root, "providers");
    if (providers && !json_is_object(providers))
        return 0;
    json_t *entry = json_object_get(providers, "agy-bin");
    if (!provider_allowed(entry, model))
        return 0;

    json_object_foreach(entry, key, value) {
        if (strchr(key, '.') || key_in(key, forbidden))
            return 0;
        if (!strcmp(key, "type")) {
            const char *type = agy_text(value);
            if (!type || (*type && strcmp(type, "agy-bin")))
                return 0;
        } else if (!strcmp(key, "safe")) {
            // Deprecated true and false both use ACP, never legacy mode.
            if (!json_is_boolean(value))
                return 0;
        } else if (!strcmp(key, "enable_hooks") || !strcmp(key, "use_websocket")) {
            if (!json_is_false(value))
                return 0;
        } else if (!strcmp(key, "env") || !strcmp(key, "headers")) {
            if (!json_is_object(value) || json_object_size(value))
                return 0;
        } else if (!strcmp(key, "base_url")) {
            const char *url = agy_text(value);
            if (!url || *url)
                return 0;
        } else if (key_in(key, blank_fields) && !blank(agy_text(value))) {
            return 0;
        }
    }
    return 1;
}
