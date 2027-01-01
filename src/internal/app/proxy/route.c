#include "internal/app/proxy/relay.h"

static const char *route_text(json_t *route, const char *key) {
    json_t *value = json_object_get(route, key);
    const char *text = js_text(route, key);
    return json_is_string(value) && json_string_length(value) == strlen(text) ? text : "";
}

int proxy_match_route(json_t *r, json_t *cfg) {
    if (!proxy_keys(r,
                 "name provider profile local_prefix upstream "
                 "allow_insecure_http enabled caller_auth set_headers allow usage model billing"))
        return 0;

    json_t *billing = json_object_get(r, "billing");
    if (billing && strcmp(route_text(r, "billing"), "unspecified") &&
        strcmp(route_text(r, "billing"), "local"))
        return 0;
    json_t *enabled = json_object_get(r, "enabled");
    json_t *insecure = json_object_get(r, "allow_insecure_http");
    if ((enabled && !json_is_boolean(enabled)) || (insecure && !json_is_boolean(insecure)))
        return 0;

    const char *provider = route_text(r, "provider"), *profile = route_text(r, "profile");
    const char *family =
        js_text(json_object_get(json_object_get(cfg, "providers"), provider), "family");
    int classified = !strcmp(profile, "typesafe") || !strcmp(profile, "openai-decisions");
    if (classified != (!strcmp(family, "classification")) || proxy_usage_mode(r) < 0)
        return 0;
    if (json_object_get(r, "model")) {
        const char *m = route_text(r, "model");
        if (!classified || !*m || strlen(m) > 128 || !isalnum((unsigned char)*m))
            return 0;
        for (; *m; m++)
            if (!isalnum((unsigned char)*m) && !strchr("._:/@-", *m))
                return 0;
    }
    if (!proxy_name(route_text(r, "name")) || !proxy_name(provider) ||
        !json_object_get(json_object_get(cfg, "providers"), provider) ||
        (!classified && !proxy_bearer_profile(profile)) || !proxy_prefix(route_text(r, "local_prefix")) ||
        !proxy_valid_url(route_text(r, "upstream"), json_is_true(insecure)))
        return 0;

    if (!json_is_object(json_object_get(r, "caller_auth")) ||
        !json_is_object(json_object_get(r, "set_headers")) ||
        !proxy_headers(r, json_object_get(cfg, "secrets")))
        return 0;

    json_t *allow = json_object_get(r, "allow");
    size_t count = json_array_size(allow);
    if (count == 0 || count > 64)
        return 0;
    for (size_t i = 0; i < count; i++) {
        json_t *entry = json_array_get(allow, i);
        const char *rule = json_string_value(entry);
        if (!rule || json_string_length(entry) != strlen(rule) || !proxy_rule(rule))
            return 0;
    }
    return 1;
}
