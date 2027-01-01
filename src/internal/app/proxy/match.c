#include "internal/app/proxy/relay.h"

const char *proxy_match(json_t *route, const char *method, const char *uri) {
    if (!json_is_true(json_object_get(route, "enabled")) || !method || !uri)
        return NULL;

    const char *mount = js_text(route, "local_prefix");
    size_t mount_len = strlen(mount);
    if (!mount_len || mount[mount_len - 1] != '/' || strncmp(uri, mount, mount_len) != 0 ||
        !proxy_path(uri))
        return NULL;

    const char *suffix = uri + mount_len - 1;

    json_t *allow = json_object_get(route, "allow");
    size_t index;
    json_t *entry;
    json_array_foreach(allow, index, entry) {
        const char *rule = json_string_value(entry);
        if (proxy_rule_matches(rule, method, suffix))
            return suffix;
    }
    return NULL;
}
