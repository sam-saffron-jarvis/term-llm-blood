#include "internal/app/proxy/proxy.h"

int proxy_has(json_t *grants, const char *route) {
    if (!json_is_array(grants) || !route)
        return 0;

    size_t len = strlen(route);
    size_t i;
    json_t *grant;
    json_array_foreach(grants, i, grant) {
        if (json_is_string(grant) && json_string_length(grant) == len &&
            memcmp(json_string_value(grant), route, len) == 0) {
            return 1;
        }
    }
    return 0;
}
