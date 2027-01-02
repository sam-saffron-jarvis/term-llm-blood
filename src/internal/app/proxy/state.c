#include "internal/app/proxy/relay.h"

static int state_strings(json_t *out, json_t *in, const char *const fields[], size_t n) {
    for (size_t i = 0; i < n; i++) {
        json_t *value = json_object_get(in, fields[i]);
        if (json_is_string(value)) {
            if (json_object_set(out, fields[i], value) != 0)
                return -1;
        } else if (json_object_set_new(out, fields[i], json_string("")) != 0) {
            return -1;
        }
    }
    return 0;
}

static json_t *state_provider(json_t *in) {
    static const char *const fields[] = {"label", "family"};
    json_t *out = json_object();
    if (out && state_strings(out, in, fields, sizeof(fields) / sizeof(fields[0])) == 0) {
        if (!*js_text(out, "family"))
            json_object_set_new(out, "family", json_string("inference"));
        json_t *client = json_object_get(in, "client");
        if (json_object_size(client) && json_object_set(out, "client", client)) {
            json_decref(out);
            return NULL;
        }
        return out;
    }
    json_decref(out);
    return NULL;
}

static json_t *state_allow(json_t *in) {
    json_t *out = json_array();
    if (!out)
        return NULL;
    size_t i;
    json_t *rule;
    json_array_foreach(in, i, rule) {
        if (json_is_string(rule) && json_array_append(out, rule) != 0) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

static json_t *state_route(json_t *in) {
    static const char *const fields[] = {"name", "provider", "profile", "local_prefix"};
    json_t *out = json_object();
    if (out && state_strings(out, in, fields, sizeof(fields) / sizeof(fields[0])) == 0 &&
        json_object_set_new(out, "enabled",
                            json_boolean(json_is_true(json_object_get(in, "enabled")))) == 0 &&
        json_object_set_new(out, "allow", state_allow(json_object_get(in, "allow"))) == 0)
        return out;
    json_decref(out);
    return NULL;
}

/* The admin handler must authenticate before exposing this projection. */
json_t *proxy_state(json_t *cfg) {
    json_t *out = json_pack("{s:{},s:[]}", "providers", "routes");
    if (!out)
        return NULL;
    json_t *providers = json_object_get(out, "providers");
    json_t *routes = json_object_get(out, "routes");
    const char *name;
    json_t *entry;
    json_object_foreach(json_object_get(cfg, "providers"), name, entry) {
        if (json_is_object(entry) &&
            json_object_set_new(providers, name, state_provider(entry)) != 0)
            goto fail;
    }
    size_t i;
    json_array_foreach(json_object_get(cfg, "routes"), i, entry) {
        if (json_is_object(entry) && json_array_append_new(routes, state_route(entry)) != 0)
            goto fail;
    }
    return out;

fail:
    json_decref(out);
    return NULL;
}
