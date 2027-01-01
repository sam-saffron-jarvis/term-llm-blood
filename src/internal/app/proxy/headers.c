#include "internal/app/proxy/proxy.h"

static int header_text_is(json_t *obj, const char *key, const char *expected) {
    json_t *value = json_object_get(obj, key);
    size_t len = strlen(expected);
    return json_is_string(value) && json_string_length(value) == len &&
           memcmp(json_string_value(value), expected, len) == 0;
}

int proxy_headers(json_t *route, json_t *secrets) {
    json_t *caller = json_object_get(route, "caller_auth");
    json_t *headers = json_object_get(route, "set_headers");
    json_t *auth = json_object_get(headers, "Authorization");
    json_t *secret = json_object_get(auth, "secret");
    const char *name = json_string_value(secret);

    return proxy_keys(caller, "header prefix") && header_text_is(caller, "header", "Authorization") &&
           header_text_is(caller, "prefix", "Bearer ") && proxy_keys(headers, "Authorization") &&
           proxy_keys(auth, "secret prefix") && header_text_is(auth, "prefix", "Bearer ") && name &&
           strlen(name) == json_string_length(secret) && proxy_name(name) &&
           json_object_get(secrets, name) != NULL;
}
