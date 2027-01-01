#include "internal/app/proxy/relay.h"
#include <string.h>

int proxy_usage_mode(json_t *route) {
    if (!json_is_object(route))
        return -1;

    json_t *usage = json_object_get(route, "usage");
    if (!usage)
        return 0;
    if (!json_is_string(usage))
        return -1;

    const char *mode = json_string_value(usage);
    size_t len = json_string_length(usage);
    // Match Go's exact policy values; canonical upstream defaults are separate.
    if (len == 0 || (len == 3 && memcmp(mode, "off", 3) == 0))
        return 0;
    if (len == 4 && memcmp(mode, "auto", 4) == 0)
        return 1;
    return -1;
}
