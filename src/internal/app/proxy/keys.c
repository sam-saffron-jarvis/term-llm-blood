#include "internal/app/proxy/proxy.h"

int proxy_keys(json_t *obj, const char *space_delimited_allowed) {
    if (!json_is_object(obj) || !space_delimited_allowed)
        return 0;

    for (void *it = json_object_iter(obj); it; it = json_object_iter_next(obj, it)) {
        const char *key = json_object_iter_key(it);
#if JANSSON_VERSION_HEX >= 0x020e00
        size_t key_len = json_object_iter_key_len(it);
#else
        size_t key_len = strlen(key);
#endif
        const char *token = space_delimited_allowed;
        for (;;) {
            token += strspn(token, " ");
            if (!*token)
                return 0;
            size_t len = strcspn(token, " ");
            if (len == key_len && memcmp(token, key, len) == 0)
                break;
            token += len;
        }
    }
    return 1;
}
