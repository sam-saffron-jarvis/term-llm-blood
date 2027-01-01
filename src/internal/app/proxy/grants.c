#include "internal/app/proxy/proxy.h"

json_t *proxy_grants(json_t *cfg, json_t *providers) {
    json_t *configured = json_object_get(cfg, "providers");
    json_t *routes = json_object_get(cfg, "routes");
    if (!json_is_object(configured) || !json_is_array(routes) || !json_is_array(providers) ||
        !json_array_size(providers))
        return NULL;

    json_t *grants = json_array();
    if (!grants)
        return NULL;

    size_t i;
    json_t *provider;
    json_array_foreach(providers, i, provider) {
        const char *id = json_string_value(provider);
        if (!id || !*id || strlen(id) != json_string_length(provider) ||
            !json_object_get(configured, id))
            goto invalid;
        for (size_t j = 0; j < i; ++j) {
            if (json_equal(provider, json_array_get(providers, j)))
                goto invalid;
        }

        size_t before = json_array_size(grants);
        size_t j;
        json_t *route;
        json_array_foreach(routes, j, route) {
            if (!json_is_true(json_object_get(route, "enabled")) ||
                !json_equal(provider, json_object_get(route, "provider")))
                continue;
            json_t *name = json_object_get(route, "name");
            if (!json_is_string(name) || json_array_append(grants, name) != 0)
                goto invalid;
        }
        if (json_array_size(grants) == before)
            goto invalid;
    }
    return grants;

invalid:
    json_decref(grants);
    return NULL;
}
