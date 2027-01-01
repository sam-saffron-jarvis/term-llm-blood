#include "internal/guardian/guardian.h"
#include "internal/llm/factory/provider.h"
#include "internal/llm/providers/responses/responses.h"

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

json_t *guardian_target(json_t *root, const char **err) {
    const char *failure = "guardian reviewer unavailable";
    json_t *guardian = json_object_get(root, "guardian");
    json_t *providers = json_object_get(root, "providers");
    if (!json_is_object(root) || (guardian && !json_is_object(guardian)) ||
        (providers && !json_is_object(providers))) goto fail;

    json_t *fallback = json_object_get(guardian, "fallback");
    if (fallback && (!json_is_object(fallback) || json_object_size(fallback))) goto fail;
    if (!target_enabled(guardian)) {
        failure = "guardian reviewer is disabled";
        goto fail;
    }
    json_t *backend = json_object_get(guardian, "backend");
    if (backend) {
        const char *s = json_string_value(backend);
        size_t n = json_string_length(backend);
        if (!s || (n && (n != 3 || memcmp(s, "llm", 3)))) {
            failure = "unsupported guardian backend";
            goto fail;
        }
    }
    json_int_t ms;
    if (!target_timeout(guardian, &ms)) {
        failure = "invalid guardian timeout";
        goto fail;
    }
    json_t *policy = json_object_get(guardian, "policy_path");
    const char *path = policy ? json_string_value(policy) : "";
    if (!path || memchr(path, 0, json_string_length(policy))) goto fail;

    char provider[129], fast[129], model[257];
    if (!target_id(guardian, "provider", provider, sizeof provider, pv_valid_name) ||
        !target_id(guardian, "model", model, sizeof model, pv_valid_model)) goto fail;
    bool pinned = *provider != '\0';
    if (!pinned && !target_id(root, "default_provider", provider, sizeof provider,
                              pv_valid_name)) goto fail;
    if (!*provider) goto fail;

    json_t *entry = json_object_get(providers, provider);
    if (entry && !json_is_object(entry)) goto fail;
    if (!*model) {
        if (!target_id(entry, "fast_provider", fast, sizeof fast, pv_valid_name)) goto fail;
        bool redirect = *fast && strcmp(fast, provider) != 0;
        if (!pinned || !redirect) {
            if (!target_id(entry, "fast_model", model, sizeof model, pv_valid_model)) goto fail;
            if (redirect) {
                json_t *dest = json_object_get(providers, fast);
                if (dest && !json_is_object(dest)) goto fail;
                if (!*model) {
                    char next[129];
                    /* A redirected fast_model is not local. Never chase a second hop. */
                    if (!target_id(dest, "fast_provider", next, sizeof next,
                                   pv_valid_name)) goto fail;
                    if (!*next && !target_id(dest, "fast_model", model, sizeof model,
                                             pv_valid_model)) goto fail;
                }
                if (*model) {
                    strcpy(provider, fast);
                    entry = dest;
                }
            }
        }
        if (!*model && !target_id(entry, "model", model, sizeof model, pv_valid_model)) goto fail;
    }
    if (!*model || (!entry && (!pv_spec(provider) || !strcmp(provider, "openai_compatible")))) goto fail;
    if (!target_enabled(entry)) {
        failure = "guardian provider is disabled";
        goto fail;
    }
    if (!pv_allowed(entry, model)) {
        /* The Guardian snapshot predates foreground selector expansion. Only
         * the delegated ChatGPT encoder can prove that an effort selector
         * actually sends a permitted base. Keep the selector for the review. */
        if (strcmp(provider, "chatgpt")) goto fail;
        json_t *wire = gpt_model(model, NULL);
        const char *base = json_string_value(json_object_get(wire, "model"));
        bool allowed = base && strcmp(base, model) && pv_allowed(entry, base);
        json_decref(wire);
        if (!allowed) goto fail;
    }

    json_t *result = json_pack("{s:s,s:s,s:s,s:I}", "provider", provider, "model", model,
                               "policy_path", path, "timeout_ms", ms);
    if (!result) goto fail;
    if (err) *err = NULL;
    return result;
fail:
    if (err) *err = failure;
    return NULL;
}
