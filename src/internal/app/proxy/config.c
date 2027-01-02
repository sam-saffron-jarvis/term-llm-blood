#include "internal/app/proxy/proxy.h"

#include "internal/app/proxy/legacyconfig/migration_providers.h"
#include "internal/llm/factory/provider.h"

static const char *const refusal_keys[] = {"cyber", "policy", "default"};

static const char *trim_span(const char *s, size_t *n) {
    if (!s) s = "";
    size_t width;
    while ((width = provider_go_space((const unsigned char *)s))) s += width;
    const char *p = s, *end = s;
    while (*p) {
        width = provider_go_space((const unsigned char *)p);
        if (width) p += width;
        else end = ++p;
    }
    *n = end - s;
    return s;
}

static int has_space(const char *s) {
    for (; *s; ++s)
        if (provider_go_space((const unsigned char *)s)) return 1;
    return 0;
}

// Like providerspec.ParseRefusalTarget, split on only the first colon.
static const char *split_target(const char *raw, char **provider, char **model) {
    *provider = *model = NULL;
    const char *colon = strchr(raw, ':');
    char *left = colon ? strndup(raw, colon - raw) : strdup(raw);
    if (!left) return "out of memory";
    size_t n;
    const char *s = trim_span(left, &n);
    *provider = strndup(s, n);
    free(left);
    if (!*provider) return "out of memory";
    if (!**provider || has_space(*provider)) return "expected provider or provider:model";
    for (char *p = *provider; *p; ++p)
        if (*p >= 'A' && *p <= 'Z') *p += 'a' - 'A';
    if (!colon) return NULL;
    s = trim_span(colon + 1, &n);
    *model = strndup(s, n);
    if (!*model) return "out of memory";
    if (!**model || has_space(*model)) return "model must be non-empty without whitespace";
    return NULL;
}

static char *refusal_model_id(const char *name, json_t *models) {
    size_t n;
    const char *model = trim_span(name, &n);
    size_t i;
    json_t *entry;
    json_array_foreach(models, i, entry) {
        size_t id_n, alias_n;
        const char *id = trim_span(json_string_value(json_object_get(entry, "id")), &id_n);
        const char *alias = trim_span(json_string_value(json_object_get(entry, "alias")), &alias_n);
        if (n && ((id_n == n && !memcmp(id, model, n)) ||
                  (alias_n == n && !memcmp(alias, model, n)))) {
            if (id_n) return strndup(id, id_n);
            break;
        }
    }
    return strndup(model, n);
}

static int normalize_rule(json_t *cfg, json_t *owner, const char *id, const char *source,
                          const char *path) {
    json_t *raw = json_object_get(owner, "on_refusal");
    if (!raw || json_is_null(raw)) return 1;
    json_t *out = json_object();
    if (!out) return 0;
    if (!json_is_object(raw) && !json_is_string(raw) && !json_is_boolean(raw)) {
        fprintf(stderr, "%s must be a provider[:model] target, off, false, or a mapping of cyber, policy, and default\n", path);
        goto fail;
    }
    if (json_is_object(raw)) {
        const char *key;
        json_t *value;
        json_object_foreach(raw, key, value) {
            (void)value;
            if (strcmp(key, "cyber") && strcmp(key, "policy") && strcmp(key, "default")) {
                fprintf(stderr, "unknown on_refusal key \"%s\"; expected cyber, policy, or default\n", key);
                goto fail;
            }
        }
    }
    for (size_t i = 0; i < 3; ++i) {
        const char *key = refusal_keys[i];
        json_t *value = json_is_object(raw) ? json_object_get(raw, key) : i == 2 ? raw : NULL;
        if (i == 2 && json_is_object(raw) && !json_object_size(raw)) value = json_false();
        if (!value) continue;
        size_t n;
        const char *s = trim_span(json_is_false(value) ? "off" : json_string_value(value), &n);
        if (!n) {
            fprintf(stderr, "on_refusal.%s must be off, false, or a non-empty provider[:model] target\n", key);
            goto fail;
        }
        if (n == 3 && !strncasecmp(s, "off", n)) {
            if (json_object_set_new(out, key, json_string("off"))) goto fail;
            continue;
        }
        json_t *target = json_stringn(s, n);
        if (!target) goto fail;
        char *provider, *model;
        const char *error = split_target(json_string_value(target), &provider, &model);
        if (!error && !strcasecmp(provider, id)) {
            json_t *models = json_object_get(cfg, "models");
            char *from = refusal_model_id(source, models);
            char *to = refusal_model_id(model ? model : js_text(cfg, "model"), models);
            if (!from || !to) error = "out of memory";
            else if (!strcmp(from, to)) error = "same";
            free(from);
            free(to);
        }
        free(provider);
        free(model);
        if (error) {
            char *quoted = json_dumps(target, JSON_ENCODE_ANY);
            if (!strcmp(error, "same"))
                fprintf(stderr, "%s.%s: target %s is the same model it is configured on\n", path, key, quoted ? quoted : "");
            else
                fprintf(stderr, "%s.%s: invalid target %s: %s\n", path, key, quoted ? quoted : "", error);
            free(quoted);
            json_decref(target);
            goto fail;
        }
        if (json_object_set_new(out, key, target)) goto fail;
    }
    return !json_object_set_new(owner, "on_refusal", out);
fail:
    json_decref(out);
    return 0;
}

static int client_config(const char *id, json_t *provider) {
    json_t *cfg = json_object_get(provider, "client");
    if (!cfg || json_is_null(cfg)) return 1;
    if (!json_is_object(cfg) || !strcmp(js_text(provider, "family"), "classification")) return 0;
    if (!normalize_rule(cfg, cfg, id, js_text(cfg, "model"), "on_refusal")) return 0;
    json_t *entry;
    size_t i;
    json_array_foreach(json_object_get(cfg, "models"), i, entry) {
        char path[64];
        snprintf(path, sizeof path, "models[%zu].on_refusal", i);
        const char *alias = js_text(entry, "alias");
        if (!normalize_rule(cfg, entry, id, *alias ? alias : js_text(entry, "id"), path)) return 0;
    }
    json_t *out = NULL;
    if (proxy_client_config_normalize(cfg, &out) != SQLITE_OK ||
        proxy_migration_validate_hint(out) != SQLITE_OK) {
        json_decref(out);
        return 0;
    }
    return !json_object_set_new(provider, "client", out);
}

json_t *proxy_project_refusal(json_t *raw, json_t *granted) {
    json_t *out = json_object();
    if (!out) return NULL;
    for (size_t i = 0; i < 3; ++i) {
        const char *key = refusal_keys[i], *target = js_text(raw, key);
        if (!*target) continue;
        char *provider, *model;
        const char *error = split_target(target, &provider, &model);
        const char *value = !error && json_object_get(granted, provider) ? target : "off";
        free(provider);
        free(model);
        if (json_object_set_new(out, key, json_string(!strcmp(target, "off") ? "off" : value))) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

int proxy_config(json_t *cfg) {
    if (!proxy_keys(cfg, "providers secrets routes defaults"))
        return 0;

    json_t *providers = json_object_get(cfg, "providers");
    json_t *secrets = json_object_get(cfg, "secrets");
    json_t *routes = json_object_get(cfg, "routes");
    size_t count = json_array_size(routes);
    if (!json_is_object(providers) || !json_is_object(secrets) || count < 1 || count > 32)
        return 0;

    json_t *defaults = json_object_get(cfg, "defaults");
    if (defaults && !json_is_object(defaults))
        return 0;
    const char *name;
    json_t *entry;
    if (defaults)
        json_object_foreach(defaults, name, entry) {
            if (!proxy_name(name) || !json_is_string(entry) || !proxy_name(json_string_value(entry)))
                return 0;
            size_t i;
            for (i = 0; i < count; i++)
                if (json_equal(entry, json_object_get(json_array_get(routes, i), "name")))
                    break;
            if (i == count)
                return 0;
        }
    json_object_foreach(providers, name, entry) {
        if (!proxy_name(name) || !proxy_keys(entry, "label family client") ||
            !json_is_string(json_object_get(entry, "label")))
            return 0;
        json_t *family = json_object_get(entry, "family");
        if (family && (!json_is_string(family) ||
                       strlen(js_text(entry, "family")) != json_string_length(family) ||
                       (strcmp(js_text(entry, "family"), "classification") &&
                        strcmp(js_text(entry, "family"), "inference"))))
            return 0;
        if (!client_config(name, entry)) return 0;
    }

    json_object_foreach(secrets, name, entry) {
        if (!proxy_name(name) || !proxy_keys(entry, "file"))
            return 0;
        const char *file = js_text(entry, "file");
        if (file[0] != '/' || strlen(file) != json_string_length(json_object_get(entry, "file")))
            return 0;
    }

    for (size_t i = 0; i < count; ++i) {
        json_t *route = json_array_get(routes, i);
        if (!proxy_match_route(route, cfg))
            return 0;
        const char *route_name = js_text(route, "name");
        const char *prefix = js_text(route, "local_prefix");
        for (size_t j = 0; j < i; ++j) {
            json_t *other = json_array_get(routes, j);
            if (strcmp(route_name, js_text(other, "name")) == 0 ||
                strcmp(prefix, js_text(other, "local_prefix")) == 0)
                return 0;
        }
    }
    return 1;
}
