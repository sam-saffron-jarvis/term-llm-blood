#include "internal/app/proxy/legacyconfig/migration_providers.h"
#include "internal/app/proxy/legacyconfig/migration_presets.h"
#include "internal/app/proxy/legacyconfig/migrate.h"

#include <string.h>

#define MAX_ROUTES 128
#define MAX_SECRETS 256
#define OLD_CLAUDE "claude-code"
#define NEW_CLAUDE "claude-bin"

static int reject(const char **error, const char *message) {
    *error = message;
    return SQLITE_ERROR;
}

static const json_t *field(const json_t *obj, const char *name) {
    /* Go's tagged struct decoding also recognizes folded field spellings. */
    const char *key;
    json_t *value;
    const json_t *out = NULL;
    json_object_foreach((json_t *)obj, key, value) {
        if (migration_equal_fold(key, name))
            out = value;
    }
    return out;
}

static int no_folded_alias(const json_t *obj, const char *name) {
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)obj, key, value) {
        if (strcmp(key, name) && migration_equal_fold(key, name))
            return 0;
    }
    return 1;
}

static int absent(const json_t *value) {
    return !value || json_is_null(value);
}

static const char *text(const json_t *obj, const char *key) {
    const char *s = json_string_value(field(obj, key));
    return s ? s : "";
}

static int valid_text(const json_t *obj, const char *key) {
    const json_t *v = field(obj, key);
    return absent(v) || (json_is_string(v) && strlen(json_string_value(v)) == json_string_length(v));
}

static int alnum_ascii(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

static int slug(const char *s) {
    if (!alnum_ascii(*s) || strlen(s) > 64)
        return 0;
    for (++s; *s; ++s) {
        if (!alnum_ascii(*s) && *s != '-' && *s != '_')
            return 0;
    }
    return 1;
}

static int check_destination(const json_t *obj, const char **error) {
    const json_t *headers = field(obj, "set_headers");
    const json_t *allow = field(obj, "allow");
    if (!valid_text(obj, "upstream") || (!absent(headers) && !json_is_object(headers)) ||
        (!absent(allow) && !json_is_array(allow)))
        return reject(error, "invalid legacy route destination fields");
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)headers, key, value) {
        if ((!absent(value) && !json_is_object(value)) || !valid_text(value, "secret") ||
            !valid_text(value, "prefix") || !valid_text(value, "value"))
            return reject(error, "invalid legacy route header fields");
    }
    size_t n;
    json_array_foreach(allow, n, value) {
        const char *s = json_string_value(value);
        if (!s || strlen(s) != json_string_length(value))
            return reject(error, "invalid legacy route Allow entry");
        if (strchr(s, '*'))
            return reject(error, "legacy '*' Allow entry must be rewritten and re-approved before upgrading");
    }
    return SQLITE_OK;
}

static int check_routes(const json_t *routes, const char **error) {
    size_t i, j;
    json_t *r, *other;
    json_array_foreach(routes, i, r) {
        if (!json_is_object(r) || !valid_text(r, "name") || !valid_text(r, "provider") ||
            !valid_text(r, "account") || !valid_text(r, "local_prefix"))
            return reject(error, "invalid legacy route identity fields");
        /* Raw route extensions survive. Reject conflicting folded identity keys
         * rather than letting a second spelling override the rewritten value. */
        if (!no_folded_alias(r, "name") || !no_folded_alias(r, "provider") ||
            !no_folded_alias(r, "profile") || !no_folded_alias(r, "local_prefix"))
            return reject(error, "legacy route uses a noncanonical identity key spelling");
        const char *name = text(r, "name");
        const char *group = text(r, "provider");
        if (!slug(name) || (*group && !slug(group)))
            return reject(error, "legacy route name or provider group is not a valid slug");
        json_array_foreach(routes, j, other) {
            if (j < i && !strcmp(name, text(other, "name")))
                return reject(error, "duplicate legacy route name; rename one route before upgrading");
            if (!*group && !strcmp(name, text(other, "provider")))
                return reject(error, "ungrouped legacy route name collides with an explicit group");
        }
        int rc = check_destination(r, error);
        if (rc != SQLITE_OK)
            return rc;
        const json_t *rules = field(r, "rules");
        if (!absent(rules) && !json_is_array(rules))
            return reject(error, "invalid legacy route rules field");
        json_array_foreach(rules, j, other) {
            if ((!absent(other) && !json_is_object(other)) || !valid_text(other, "path_prefix"))
                return reject(error, "invalid legacy route rule");
            if ((rc = check_destination(other, error)) != SQLITE_OK)
                return rc;
        }
    }
    return SQLITE_OK;
}

static const char *provider_name(const json_t *routes, const proxy_migration_legacy_group *group,
                                 const proxy_migration_legacy_preset **matched, const char **error) {
    const proxy_migration_legacy_preset *family = NULL;
    const char *primary = NULL, *builtin = NULL;
    int explicit = *text(json_array_get(routes, group->routes[0]), "provider") != '\0';
    for (size_t i = 0; i < group->route_count; ++i) {
        size_t index = group->routes[i];
        const char *name = text(json_array_get(routes, index), "name");
        const proxy_migration_legacy_preset *preset = matched[index];
        if (!builtin && proxy_migration_preset_builtin(name))
            builtin = name;
        if (!preset)
            continue;
        if (explicit && proxy_migration_preset_native(preset->kind)) {
            reject(error, "explicit group contains a native route; remove its group before upgrading");
            return NULL;
        }
        const proxy_migration_legacy_preset *parent = proxy_migration_preset_primary(preset);
        if (!parent)
            parent = preset;
        if (explicit && family && family != parent) {
            reject(error, "explicit group mixes companion sets; split the group before upgrading");
            return NULL;
        }
        family = parent;
        if (preset == parent && !primary)
            primary = name;
    }
    if (family && *family->family) {
        if (explicit && strcmp(group->id, family->id)) {
            reject(error, "non-inference group must use its canonical provider name");
            return NULL;
        }
        return family->id;
    }
    if (explicit)
        return group->id;
    if (primary)
        return primary;
    if (builtin)
        return builtin;
    return text(json_array_get(routes, group->routes[0]), "name");
}

static int set_text(json_t *obj, const char *key, const char *value) {
    return json_object_set_new(obj, key, json_string(value));
}

static int migrate_hints(const json_t *raw, const json_t *aliases, json_t *providers,
                         const char **error) {
    json_t *seen = json_object();
    if (!seen)
        return SQLITE_NOMEM;
    int rc = SQLITE_OK;
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)raw, key, value) {
        json_t *comparison = NULL, *wire = NULL;
        rc = proxy_migration_hint(value, &comparison, &wire);
        if (rc == SQLITE_ERROR) {
            reject(error, "invalid legacy client hint field or model entry");
        } else if (rc == SQLITE_OK && comparison) {
            const char *owner = json_string_value(json_object_get(aliases, key));
            json_t *provider = owner ? json_object_get(providers, owner) : NULL;
            if (!provider) {
                rc = reject(error, "client hint does not match a route or group; remove the unused hint");
            } else {
                json_t *earlier = json_object_get(seen, owner);
                if (earlier && !json_equal(earlier, comparison))
                    rc = reject(error, "provider has conflicting client hints; choose one hint before upgrading");
                else if (json_object_set(seen, owner, comparison) || json_object_set(provider, "client", wire))
                    rc = SQLITE_NOMEM;
            }
        }
        json_decref(comparison);
        json_decref(wire);
        if (rc != SQLITE_OK)
            break;
    }
    json_decref(seen);
    return rc;
}

int proxy_migrate_providers(json_t *doc, const json_t *account_kinds, int *renamed,
                          const char **error) {
    *error = NULL;
    *renamed = 0;
    if (!json_is_object(doc))
        return reject(error, "invalid stored v8 configuration object");
    if (!no_folded_alias(doc, "routes") || !no_folded_alias(doc, "secrets") ||
        !no_folded_alias(doc, "providers") || !no_folded_alias(doc, "defaults"))
        return reject(error, "legacy config uses a noncanonical identity key spelling");
    json_t *routes = json_object_get(doc, "routes");
    json_t *secrets = json_object_get(doc, "secrets");
    json_t *raw_hints = json_object_get(doc, "providers");
    if ((!absent(routes) && !json_is_array(routes)) || (!absent(secrets) && !json_is_object(secrets)) ||
        (!absent(raw_hints) && !json_is_object(raw_hints)))
        return reject(error, "invalid stored v8 routes, secrets or providers shape");
    if (json_array_size(routes) > MAX_ROUTES || json_object_size(secrets) > MAX_SECRETS)
        return reject(error, "at most 128 routes and 256 secret references are supported");
    int rc = check_routes(routes, error);
    if (rc != SQLITE_OK)
        return rc;
    proxy_migration_legacy_groups grouping = {0};
    rc = proxy_migration_group_routes(routes, account_kinds, &grouping);
    if (rc != SQLITE_OK)
        return rc;
    json_t *aliases = json_object(), *providers = json_object();
    const char *owners[MAX_ROUTES] = {0};
    size_t claude = MAX_ROUTES;
    rc = SQLITE_NOMEM;
    if (!aliases || !providers)
        goto done;
    for (size_t g = 0; g < grouping.group_count; ++g) {
        const proxy_migration_legacy_group *group = &grouping.groups[g];
        const char *name = provider_name(routes, group, grouping.matched, error);
        if (!name) {
            rc = SQLITE_ERROR;
            goto done;
        }
        if (json_object_get(providers, name)) {
            rc = reject(error, "legacy routes require the same provider name; rename a route or group");
            goto done;
        }
        if (json_object_set_new(providers, name, json_pack("{s:s}", "label", group->label)))
            goto done;
        for (size_t i = 0; i < group->route_count; ++i) {
            size_t index = group->routes[i];
            const char *route = text(json_array_get(routes, index), "name");
            owners[index] = name;
            if (set_text(aliases, route, name))
                goto done;
            if (!strcmp(route, OLD_CLAUDE))
                claude = index;
        }
    }
    for (size_t i = 0; i < json_array_size(routes); ++i) {
        const char *route = text(json_array_get(routes, i), "name");
        if (json_object_get(providers, route) && strcmp(route, owners[i])) {
            rc = reject(error, "provider name conflicts with a route owned by another provider");
            goto done;
        }
    }
    /* Explicit and inferred group IDs take precedence over route-name hints. */
    for (size_t g = 0; g < grouping.group_count; ++g) {
        const proxy_migration_legacy_group *group = &grouping.groups[g];
        if (set_text(aliases, group->id, owners[group->routes[0]]))
            goto done;
    }
    rc = migrate_hints(raw_hints, aliases, providers, error);
    if (rc != SQLITE_OK)
        goto done;
    if (claude != MAX_ROUTES) {
        if (json_object_get(aliases, NEW_CLAUDE) || json_object_get(providers, NEW_CLAUDE)) {
            rc = reject(error, "cannot rename claude-code: claude-bin route or provider is occupied");
            goto done;
        }
        for (size_t i = 0; i < json_array_size(routes); ++i) {
            if (!strcmp(text(json_array_get(routes, i), "local_prefix"), "/claude-bin/")) {
                rc = reject(error, "cannot rename claude-code: /claude-bin/ prefix is occupied");
                goto done;
            }
            if (i != claude && !strcmp(owners[i], owners[claude])) {
                rc = reject(error, "claude-code shares a provider; split the group before upgrading");
                goto done;
            }
        }
        if (json_object_set(providers, NEW_CLAUDE, json_object_get(providers, owners[claude]))) {
            rc = SQLITE_NOMEM;
            goto done;
        }
        json_object_del(providers, owners[claude]);
        owners[claude] = NEW_CLAUDE;
    }
    rc = SQLITE_NOMEM;
    for (size_t i = 0; i < json_array_size(routes); ++i) {
        json_t *route = json_array_get(routes, i);
        const char *local = text(route, "local_prefix");
        const proxy_migration_legacy_preset *p = grouping.matched[i];
        if (i == claude && set_text(route, "name", NEW_CLAUDE))
            goto done;
        if (i == claude && !strcmp(local, "/claude-code/"))
            local = "/claude-bin/";
        if (set_text(route, "local_prefix", local) || set_text(route, "provider", owners[i]))
            goto done;
        if (p) {
            if (set_text(route, "profile", !strcmp(p->id, OLD_CLAUDE) ? NEW_CLAUDE : p->id))
                goto done;
        } else {
            json_object_del(route, "profile");
        }
    }
    const char *key;
    json_t *secret;
    json_object_foreach(secrets, key, secret) {
        if (!absent(secret) && !json_is_object(secret)) {
            rc = reject(error, "invalid legacy secret reference shape");
            goto done;
        }
        if (json_is_object(secret))
            json_object_del(secret, "origin");
    }
    if ((!secrets && json_object_set_new(doc, "secrets", json_null())) ||
        (!routes && json_object_set_new(doc, "routes", json_array())) ||
        json_object_set(doc, "providers", providers))
        goto done;
    json_object_del(doc, "defaults");
    *renamed = claude != MAX_ROUTES;
    rc = SQLITE_OK;
done:
    json_decref(aliases);
    json_decref(providers);
    proxy_migration_free_groups(&grouping);
    return rc;
}
