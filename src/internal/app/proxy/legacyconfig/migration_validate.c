#include "internal/app/proxy/legacyconfig/migration_validate.h"
#include "internal/app/proxy/legacyconfig/migration_presets.h"
#include "internal/app/proxy/legacyconfig/migration_providers.h"
#include "internal/app/serve/jobs/jobs.h"

/* The Go migration validates the rewritten plan, not an activated proxy. The
 * runtime's proxy_rule/proxy_name have different grammars. Do not interpret paths,
 * look up accounts or resolve destinations/headers during this upgrade. */
static int alnum_ascii(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

static int identifier(const char *value, size_t max, const char *extra) {
    if (!alnum_ascii(*value))
        return 0;
    for (size_t i = 1; value[i]; ++i)
        if (i >= max || (!alnum_ascii(value[i]) && !strchr(extra, value[i])))
            return 0;
    return 1;
}

/* Legacy '*' entries must be re-approved, even those that would satisfy
 * today's catch-all syntax. Canonical paths are absolute, unescaped and
 * already clean, optionally with a final slash. */
static int valid_allow(const char *entry) {
    const char *space = entry ? strchr(entry, ' ') : NULL;
    if (!space || space == entry || !strncmp(entry, "CONNECT ", 8))
        return 0;
    for (const char *p = entry; p < space; ++p)
        if (!(*p >= 'A' && *p <= 'Z') && !(*p >= '0' && *p <= '9') && !strchr("!#$%&'+-.^_`|~", *p))
            return 0;
    const char *path = space + 1;
    if (*path == '=')
        ++path;
    if (*path != '/' || strlen(path) > 8192)
        return 0;
    for (const char *p = path + 1; *p; ++p) {
        if ((unsigned char)*p < 32 || *p == 127 || strchr("\\%?# *", *p))
            return 0;
        if (p[-1] == '/' && (*p == '/' || (*p == '.' && (!p[1] || p[1] == '/' ||
                                                         (p[1] == '.' && (!p[2] || p[2] == '/'))))))
            return 0;
    }
    return 1;
}

static int allow_list(json_t *route) {
    json_t *list = json_object_get(route, "allow"), *item;
    if (json_array_size(list) > 128)
        return 0;
    size_t i;
    json_array_foreach(list, i, item) {
        if (!valid_allow(json_string_value(item)))
            return 0;
        for (size_t j = 0; j < i; ++j)
            if (json_equal(item, json_array_get(list, j)))
                return 0;
    }
    return 1;
}

static int present(json_t *route, const char *name) {
    json_t *value = json_object_get(route, name);
    return value && !json_is_null(value);
}

static int policy(json_t *route, const proxy_migration_current_profile *profile) {
    const char *account = js_text(route, "account"), *model = js_text(route, "model");
    const char *redirects = js_text(route, "redirects"), *usage = js_text(route, "usage");
    if ((*account && !identifier(account, 64, "_-")) ||
        (*redirects && strcmp(redirects, "passthrough") && strcmp(redirects, "refuse")) ||
        (*usage && strcmp(usage, "auto") && strcmp(usage, "off")) ||
        (*model && (!profile || !*profile->model_path || !identifier(model, 128, "._:/@-"))) ||
        present(route, "client_values") || present(route, "rate_limit_per_minute") || !allow_list(route))
        return 0;
    size_t i;
    json_t *rule;
    json_array_foreach(json_object_get(route, "rules"), i, rule) if (!allow_list(rule)) return 0;
    return 1;
}

typedef struct {
    const char *name, *owner;
    const proxy_migration_current_profile *profile;
    json_t *route;
} planned_route;

static const char *parent(const proxy_migration_current_profile *profile) {
    if (!profile)
        return "";
    return *profile->parent ? profile->parent : profile->id;
}

static int provider(const char *id, json_t *data, const planned_route *routes, size_t count) {
    const proxy_migration_current_profile *primary = NULL;
    json_t *client = json_object_get(data, "client"), *first = NULL;
    size_t members = 0, inference = 0;
    /* legacyconfig emits label and optional client only: no relay family,
     * spending limits or default selectors can originate in this transition. */
    if (!identifier(id, 64, "_-") || !json_is_object(data) || present(data, "family") ||
        present(data, "spend_limit"))
        return SQLITE_MISMATCH;
    for (size_t i = 0; i < count; ++i) {
        if (strcmp(id, routes[i].owner)) {
            if (!strcmp(id, routes[i].name))
                return SQLITE_MISMATCH;
            continue;
        }
        if (!members++)
            first = routes[i].route;
        const proxy_migration_current_profile *p = routes[i].profile;
        if (!p || p->inference)
            ++inference;
        if (p && (!primary || (strcmp(primary->id, id) && (!strcmp(p->id, id) || !*p->parent))))
            primary = p;
    }
    if (!members)
        return SQLITE_MISMATCH;
    const char *family = primary ? primary->family : "inference";
    if (!strcmp(family, "classification") || (primary && *primary->embed_provider)) {
        if (members != 1 || json_is_true(json_object_get(first, "websocket")) ||
            json_array_size(json_object_get(first, "rules")))
            return SQLITE_MISMATCH;
        if (!strcmp(family, "classification"))
            return *primary->classify_provider && !client ? SQLITE_OK : SQLITE_MISMATCH;
        if (client && json_object_size(client) > (size_t)present(client, "model"))
            return SQLITE_MISMATCH;
    } else {
        for (size_t i = 0; i < count; ++i)
            if (!strcmp(id, routes[i].owner) && routes[i].profile &&
                strcmp(parent(routes[i].profile), parent(primary)))
                return SQLITE_MISMATCH;
        const char *builtin = proxy_migration_builtin_provider_type(id);
        int canonical = !strcmp(id, parent(primary));
        if (!strcmp(family, "search") || !strcmp(family, "media") || !strcmp(family, "embeddings"))
            return canonical && !builtin && !client ? SQLITE_OK : SQLITE_MISMATCH;
        if (strcmp(family, "inference") || (!canonical && inference != 1) ||
            (builtin && strcmp(primary ? primary->provider : js_text(client, "type"), builtin)))
            return SQLITE_MISMATCH;
    }
    return client ? proxy_migration_validate_hint(client) : SQLITE_OK;
}

int proxy_migration_validate_config(const json_t *document) {
    json_t *routes = json_object_get(document, "routes"),
           *providers = json_object_get(document, "providers");
    size_t n = json_array_size(routes);
    if (n > 128 || json_object_size(json_object_get(document, "secrets")) > 256 ||
        !json_is_object(providers) || json_object_size(providers) > n ||
        json_object_get(document, "defaults"))
        return SQLITE_MISMATCH;
    planned_route plan[128];
    json_t *r;
    size_t i;
    json_array_foreach(routes, i, r) {
        const char *name = js_text(r, "name"), *owner = js_text(r, "provider");
        const char *profile = js_text(r, "profile");
        const proxy_migration_current_profile *p = proxy_migration_profile_by_id(profile);
        if (!identifier(name, 64, "_-") || !json_object_get(providers, owner) || (*profile && !p) ||
            !policy(r, p))
            return SQLITE_MISMATCH;
        for (size_t j = 0; j < i; ++j)
            if (!strcmp(name, plan[j].name))
                return SQLITE_MISMATCH;
        plan[i] = (planned_route){name, owner, p, r};
    }
    const char *id;
    json_t *data;
    json_object_foreach(providers, id, data) {
        int rc = provider(id, data, plan, n);
        if (rc)
            return rc;
    }
    return SQLITE_OK;
}
