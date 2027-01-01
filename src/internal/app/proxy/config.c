#include "internal/app/proxy/proxy.h"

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
        if (!proxy_name(name) || !proxy_keys(entry, "label family") ||
            !json_is_string(json_object_get(entry, "label")))
            return 0;
        json_t *family = json_object_get(entry, "family");
        if (family && (!json_is_string(family) ||
                       strlen(js_text(entry, "family")) != json_string_length(family) ||
                       (strcmp(js_text(entry, "family"), "classification") &&
                        strcmp(js_text(entry, "family"), "inference"))))
            return 0;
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
