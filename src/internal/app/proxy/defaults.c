#include "internal/app/proxy/relay.h"

static json_t *visible_provider_for_route(json_t *visible, json_t *name) {
    size_t i;
    json_t *provider;
    json_array_foreach(visible, i, provider) {
        json_t *id = json_object_get(provider, "id");
        if (!json_is_string(id) || !json_string_length(id))
            continue;

        size_t j;
        json_t *route;
        json_array_foreach(json_object_get(provider, "routes"), j, route) {
            if (json_equal(name, json_object_get(route, "name")))
                return id;
        }
    }
    return NULL;
}

json_t *proxy_defaults(json_t *cfg, json_t *visible) {
    json_t *out = json_object();
    json_t *defaults = json_object_get(cfg, "defaults");
    if (!out || !json_is_object(defaults))
        return out;

    const char *slot;
    json_t *name;
    json_object_foreach(defaults, slot, name) {
        if (!json_is_string(name) || !json_string_length(name))
            continue;

        // Discovery already excludes disabled and ungranted routes.
        json_t *id = visible_provider_for_route(visible, name);
        if (id && json_object_set(out, slot, id)) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}
