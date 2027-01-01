#include "internal/app/proxy/relay.h"

static int compare_provider_ids(const void *a, const void *b) {
    const char *const *left = a;
    const char *const *right = b;
    return strcmp(*left, *right);
}

static json_t *discovery_routes(json_t *routes, json_t *grants, const char *id) {
    json_t *out = json_array();
    if (!out)
        return NULL;

    size_t i;
    json_t *route;
    json_array_foreach(routes, i, route) {
        const char *name = js_text(route, "name");
        if (!json_is_true(json_object_get(route, "enabled")) ||
            strcmp(js_text(route, "provider"), id) || !proxy_has(grants, name))
            continue;

        json_t *info = json_pack("{s:s,s:s,s:s,s:b}", "name", name, "local_prefix",
                                 js_text(route, "local_prefix"), "profile",
                                 js_text(route, "profile"), "websocket", 0);
        if (!info || json_array_append_new(out, info)) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

json_t *proxy_discovery(json_t *cfg, json_t *grants, int64_t rev) {
    json_t *providers = json_object_get(cfg, "providers");
    json_t *routes = json_object_get(cfg, "routes");
    size_t count = json_object_size(providers);
    const char **ids = count ? calloc(count, sizeof(*ids)) : NULL;
    if (count && !ids)
        return NULL;

    json_t *out = json_array();
    json_t *result = NULL;
    if (!out)
        goto done;

    if (count) {
        size_t i = 0;
        for (void *it = json_object_iter(providers); it; it = json_object_iter_next(providers, it))
            ids[i++] = json_object_iter_key(it);
        qsort(ids, count, sizeof(*ids), compare_provider_ids);
    }
    for (size_t i = 0; i < count; ++i) {
        json_t *visible = discovery_routes(routes, grants, ids[i]);
        if (!visible)
            goto done;
        if (json_array_size(visible)) {
            json_t *provider = json_pack(
                "{s:s,s:s,s:O}", "id", ids[i], "family",
                !strcmp(js_text(json_object_get(providers, ids[i]), "family"), "classification")
                    ? "classification"
                    : "inference",
                "routes", visible);
            json_decref(visible);
            if (!provider || json_array_append_new(out, provider))
                goto done;
        } else {
            json_decref(visible);
        }
    }
    result = json_pack("{s:I,s:O,s:o}", "revision", (json_int_t)rev, "providers", out, "defaults",
                       proxy_defaults(cfg, out));

done:
    json_decref(out);
    free(ids);
    return result;
}
