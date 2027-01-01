#include "internal/guardian/guardian.h"
#include "internal/llm/factory/provider.h"
#include "internal/llm/providers/responses/responses.h"
#include <strings.h>

/* Trim padding without accepting control characters in display identifiers. */
static bool target_id(json_t *obj, const char *key, char *out, size_t cap,
                      int (*valid)(const char *)) {
    json_t *v = json_object_get(obj, key);
    out[0] = '\0';
    if (!v) return true;
    const char *s = json_string_value(v);
    size_t n = json_string_length(v);
    if (!s || memchr(s, 0, n)) return false;
    while (n && *s == ' ') { ++s; --n; }
    while (n && s[n - 1] == ' ') --n;
    if (n >= cap) return false;
    memcpy(out, s, n);
    out[n] = '\0';
    return !n || valid(out);
}

static bool target_enabled(json_t *obj) {
    json_t *v = json_object_get(obj, "enabled");
    return !v || json_is_true(v);
}

static bool target_timeout(json_t *guardian, json_int_t *ms) {
    json_t *v = json_object_get(guardian, "timeout_seconds");
    *ms = 90000;
    if (!v) return true;
    const json_int_t max_seconds = INT64_MAX / 1000;
    json_int_t seconds = 0;
    if (json_is_integer(v)) {
        seconds = json_integer_value(v);
    } else {
        const char *s = json_string_value(v);
        size_t n = json_string_length(v);
        if (!s || !n) return false;
        for (size_t i = 0; i < n; ++i) {
            if (s[i] < '0' || s[i] > '9') return false;
            int digit = s[i] - '0';
            if (seconds > (max_seconds - digit) / 10) return false;
            seconds = seconds * 10 + digit;
        }
    }
    if (seconds <= 0 || seconds > max_seconds) return false;
    *ms = seconds * 1000;
    return true;
}

static bool blank(const char *s) {
    while (*s == ' ' || (*s >= '\t' && *s <= '\r')) ++s;
    return !*s;
}

// A string setting, or "" when absent or null. Anything else is malformed.
static const char *optional_text(json_t *obj, const char *key) {
    json_t *v = json_object_get(obj, key);
    if (!v || json_is_null(v)) return "";
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : NULL;
}

static bool optional_object(json_t *v) { return !v || json_is_null(v) || json_is_object(v); }

static bool spelled(const char *s, const char *word) {
    while (*s == ' ' || (*s >= '\t' && *s <= '\r')) ++s;
    size_t n = strlen(word);
    return !strncmp(s, word, n) && blank(s + n);
}

// Go's resolveGuardianTargetFor. `overrides` is guardian itself for the LLM
// backend and guardian.fallback for the classify backend.
static bool reviewer(json_t *root, json_t *overrides, char provider[129], char model[257],
                     const char **failure) {
    json_t *providers = json_object_get(root, "providers");
    char fast[129];
    provider[0] = model[0] = '\0';
    if (!target_id(overrides, "provider", provider, 129, provider_valid_name) ||
        !target_id(overrides, "model", model, 257, provider_valid_model)) return false;
    bool pinned = *provider != '\0';
    if (!pinned && !target_id(root, "default_provider", provider, 129,
                              provider_valid_name)) return false;
    if (!*provider) return false;

    json_t *entry = json_object_get(providers, provider);
    if (entry && !json_is_object(entry)) return false;
    if (!*model) {
        if (!target_id(entry, "fast_provider", fast, sizeof fast, provider_valid_name)) return false;
        bool redirect = *fast && strcmp(fast, provider) != 0;
        if (!pinned || !redirect) {
            if (!target_id(entry, "fast_model", model, 257, provider_valid_model)) return false;
            if (redirect) {
                json_t *dest = json_object_get(providers, fast);
                if (dest && !json_is_object(dest)) return false;
                if (!*model) {
                    char next[129];
                    /* A redirected fast_model is not local. Never chase a second hop. */
                    if (!target_id(dest, "fast_provider", next, sizeof next,
                                   provider_valid_name)) return false;
                    if (!*next && !target_id(dest, "fast_model", model, 257,
                                             provider_valid_model)) return false;
                }
                if (*model) {
                    strcpy(provider, fast);
                    entry = dest;
                }
            }
        }
        if (!*model && !target_id(entry, "model", model, 257, provider_valid_model)) return false;
    }
    if (!*model || (!entry && (!provider_spec(provider) || !strcmp(provider, "openai_compatible")))) return false;
    if (!target_enabled(entry)) {
        *failure = "guardian provider is disabled";
        return false;
    }
    if (!provider_allowed(entry, model)) {
        /* The Guardian snapshot predates foreground selector expansion. Only
         * the delegated ChatGPT encoder can prove that an effort selector
         * actually sends a permitted base. Keep the selector for the review. */
        if (strcmp(provider, "chatgpt")) return false;
        json_t *wire = gpt_model(model, NULL);
        const char *base = json_string_value(json_object_get(wire, "model"));
        bool allowed = base && strcmp(base, model) && provider_allowed(entry, base);
        json_decref(wire);
        if (!allowed) return false;
    }
    return true;
}

static bool min_confidence(json_t *classify, double *out) {
    json_t *v = json_object_get(classify, "min_confidence");
    *out = 0.15;
    if (!v || json_is_null(v)) return true;
    if (json_is_number(v)) {
        *out = json_number_value(v);
    } else {
        const char *s = json_string_value(v);
        char *end = NULL;
        if (!s || !*s || strlen(s) != json_string_length(v)) return false;
        *out = strtod(s, &end);
        if (*end) return false;
    }
    return *out >= 0 && *out <= 1; // Also rejects NaN.
}

// The non-secret classify.providers fields Blood selects on.
static json_t *local_classifiers(json_t *classify) {
    json_t *providers = json_object_get(classify, "providers"), *out = json_array(), *entry;
    if (!out || !optional_object(providers)) goto fail;
    const char *name;
    json_object_foreach(providers, name, entry) {
        if (!optional_object(entry)) goto fail;
        const char *type = optional_text(entry, "type"), *model = optional_text(entry, "model"),
                   *images = optional_text(entry, "images");
        json_t *timeout = json_object_get(entry, "timeout_seconds");
        json_int_t seconds = 0;
        if (timeout && !json_is_null(timeout)) {
            if (json_is_integer(timeout)) seconds = json_integer_value(timeout);
            else {
                const char *s = json_string_value(timeout);
                if (!s || !*s || strspn(s, "0123456789") != strlen(s) || strlen(s) > 9) goto fail;
                seconds = strtoll(s, NULL, 10);
            }
        }
        if (!type || !model || !images || seconds < 0) goto fail;
        if (json_array_append_new(out, json_pack("{s:s,s:s,s:s,s:s,s:I}", "name", name, "kind", type,
                                                 "model", model, "images", images,
                                                 "timeout_seconds", seconds))) goto fail;
    }
    return out;
fail:
    json_decref(out);
    return NULL;
}

static bool string_list(json_t *v) {
    size_t i;
    json_t *item;
    if (!json_is_array(v)) return false;
    json_array_foreach(v, i, item)
        if (!json_is_string(item)) return false;
    return true;
}

static json_t *classify_settings(json_t *root, json_t *guardian, const char **failure) {
    json_t *classify = json_object_get(root, "classify"), *proxy = json_object_get(root, "proxy");
    json_t *local = json_object_get(guardian, "classify");
    if (!optional_object(classify) || !optional_object(proxy) || !optional_object(local)) return NULL;
    double threshold;
    if (!min_confidence(local, &threshold)) {
        *failure = "guardian.classify.min_confidence must be between 0 and 1";
        return NULL;
    }
    const char *selected = optional_text(local, "provider"), *url = optional_text(proxy, "url");
    json_t *fallback_default = json_object_get(classify, "default_provider");
    const char *chosen = optional_text(classify, "default_provider");
    json_t *requested = json_object_get(proxy, "providers"), *direct = json_object_get(proxy, "direct");
    if (!selected || !url || !chosen || (requested && !string_list(requested)) ||
        (direct && !json_is_null(direct) && !string_list(direct))) return NULL;
    json_t *providers = local_classifiers(classify);
    if (!providers) return NULL;
    json_t *out = json_pack("{s:s,s:o,s:b,s:f}", "selected", selected, "providers", providers,
                            "proxy", !blank(url), "min_confidence", threshold);
    if (!out) return NULL;
    if (json_object_set_new(out, "default_provider", fallback_default ? json_string(chosen) : json_null()) ||
        json_object_set_new(out, "requested", requested ? json_deep_copy(requested) : json_null()) ||
        json_object_set_new(out, "direct", json_is_array(direct) ? json_deep_copy(direct) : json_array())) {
        json_decref(out);
        return NULL;
    }
    return out;
}

json_t *guardian_target(json_t *root, const char **err) {
    const char *failure = "guardian reviewer unavailable";
    json_t *guardian = json_object_get(root, "guardian");
    json_t *providers = json_object_get(root, "providers");
    json_t *settings = NULL, *result = NULL;
    if (!json_is_object(root) || (guardian && !json_is_object(guardian)) ||
        (providers && !json_is_object(providers))) goto fail;
    if (!target_enabled(guardian)) {
        failure = "guardian reviewer is disabled";
        goto fail;
    }

    const char *backend = optional_text(guardian, "backend");
    bool classify = backend && spelled(backend, "classify");
    if (!backend || (!classify && !blank(backend) && !spelled(backend, "llm"))) {
        failure = "unsupported guardian backend";
        goto fail;
    }

    json_t *fallback = json_object_get(guardian, "fallback");
    if (!optional_object(fallback)) goto fail;
    const char *second = optional_text(fallback, "provider"), *second_model = optional_text(fallback, "model"),
               *log_path = optional_text(fallback, "log_path");
    if (!second || !second_model || !log_path) goto fail;
    bool enabled = !blank(second) || !blank(second_model);
    if (!blank(log_path) && !enabled) {
        failure = "guardian.fallback.log_path requires guardian.fallback.provider or guardian.fallback.model";
        goto fail;
    }
    if (!classify && (enabled || !blank(log_path))) {
        failure = "guardian.fallback requires guardian.backend: classify";
        goto fail;
    }
    const char *trimmed = log_path;
    while (*trimmed == ' ') ++trimmed;
    if (!blank(log_path) && *trimmed != '/' && *trimmed != '~' &&
        strcasecmp(trimmed, "off")) {
        failure = "guardian.fallback.log_path must be absolute, start with ~, or be off";
        goto fail;
    }

    json_int_t ms;
    if (!target_timeout(guardian, &ms)) {
        failure = "invalid guardian timeout";
        goto fail;
    }
    json_t *policy = json_object_get(guardian, "policy_path");
    const char *path = policy ? json_string_value(policy) : "";
    if (!path || memchr(path, 0, json_string_length(policy))) goto fail;

    // The classify backend without a fallback has no LLM reviewer at all.
    char provider[129] = "", model[257] = "";
    if ((!classify || enabled) &&
        !reviewer(root, classify ? fallback : guardian, provider, model, &failure)) goto fail;
    if (classify) {
        settings = classify_settings(root, guardian, &failure);
        if (!settings ||
            json_object_set_new(settings, "log_path", json_string(log_path)) ||
            json_object_set_new(settings, "fallback_provider", json_string(provider)) ||
            json_object_set_new(settings, "fallback_model", json_string(model))) goto fail;
    }

    result = json_pack("{s:s,s:s,s:s,s:I}", "provider", provider, "model", model,
                       "policy_path", path, "timeout_ms", ms);
    if (!result || (settings && json_object_set(result, "classify", settings))) goto fail;
    json_decref(settings);
    if (err) *err = NULL;
    return result;
fail:
    json_decref(settings);
    json_decref(result);
    if (err) *err = failure;
    return NULL;
}
