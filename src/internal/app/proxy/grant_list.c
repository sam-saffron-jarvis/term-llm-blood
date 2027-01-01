#include "internal/app/proxy/listener/native.h"
#include <string.h>

static int grant_name_valid(json_t *name) {

    const char *s = json_string_value(name);
    size_t len = json_string_length(name);
    return s && len > 0 && len <= 80 && strlen(s) == len && proxy_name(s);
}

json_t *proxy_explicit_grants(json_t *cfg, json_t *names) {
    if (!json_is_array(names) || json_array_size(names) > 128)
        return NULL;

    json_t *routes = json_object_get(cfg, "routes");
    size_t i;
    json_t *name;
    json_array_foreach(names, i, name) {
        if (!grant_name_valid(name))
            return NULL;
        for (size_t j = 0; j < i; ++j) {
            if (json_equal(name, json_array_get(names, j)))
                return NULL;
        }

        size_t j;
        json_t *route;
        int found = 0;
        json_array_foreach(routes, j, route) {
            if (json_is_true(json_object_get(route, "enabled")) &&
                json_equal(name, json_object_get(route, "name"))) {
                found = 1;
                break;
            }
        }
        if (!found)
            return NULL;
    }
    return json_copy(names);
}
