#include "internal/app/proxy/relay.h"

static int compare_provider_ids(const void *a, const void *b) {
    const char *const *left = a;
    const char *const *right = b;
    return strcmp(*left, *right);
}

static json_t *discovery_routes(json_t *routes, json_t *grants, const char *id) {
    json_t *out = json_array();
    if (!out)
        return NULL;

    size_t i;
    json_t *route;
    json_array_foreach(routes, i, route) {
        const char *name = js_text(route, "name");
        if (!json_is_true(json_object_get(route, "enabled")) ||
            strcmp(js_text(route, "provider"), id) || !proxy_has(grants, name))
            continue;

        json_t *info = json_pack("{s:s,s:s,s:s,s:b}", "name", name, "local_prefix",
                                 js_text(route, "local_prefix"), "profile",
                                 js_text(route, "profile"), "websocket", 0);
        if (!info || json_array_append_new(out, info)) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

unsigned proxy_discovery_caps(const char *value, size_t len) {
    unsigned caps = 0;
    while (len) {
        size_t n = 0;
        while (n < len && value[n] != ',') ++n;
        size_t first = 0, last = n;
        while (first < last && (value[first] == ' ' || value[first] == '\t')) ++first;
        while (last > first && (value[last - 1] == ' ' || value[last - 1] == '\t')) --last;
        if (last - first == 10 && !memcmp(value + first, "on-refusal", 10)) caps |= PROXY_CAP_ON_REFUSAL;
        if (last - first == 11 && !memcmp(value + first, "stall-guard", 11)) caps |= PROXY_CAP_STALL_GUARD;
        size_t advance = n + (n < len);
        value += advance;
        len -= advance;
    }
    return caps;
}

static int project_row(json_t *row, unsigned caps, json_t *targets) {
    if (!(caps & PROXY_CAP_STALL_GUARD)) json_object_del(row, "stall_guard");
    json_t *rule = json_object_get(row, "on_refusal");
    if (!(caps & PROXY_CAP_ON_REFUSAL)) json_object_del(row, "on_refusal");
    else if (rule && json_object_set_new(row, "on_refusal", proxy_project_refusal(rule, targets))) return 0;
    return 1;
}

static int project_client(json_t *provider, json_t *cfg, unsigned caps, json_t *targets) {
    if (!json_is_object(cfg)) return 1;
    json_t *out = json_deep_copy(cfg);
    if (!out) return 0;
    json_object_del(out, "headers");
    int ok = project_row(out, caps, targets);
    json_t *models = json_object_get(out, "models");
    json_t *row;
    size_t i;
    json_array_foreach(models, i, row) {
        if (!json_is_object(row)) continue;
        if (!project_row(row, caps, targets)) { ok = 0; break; }
        json_t *id = json_object_get(row, "id");
        if (id && json_object_size(row) == 1 && json_array_set(models, i, id)) { ok = 0; break; }
    }
    if (ok && json_object_size(out)) ok = !json_object_set(provider, "config", out);
    json_decref(out);
    return ok;
}

json_t *proxy_discovery(json_t *cfg, json_t *grants, int64_t rev, unsigned caps) {
    json_t *providers = json_object_get(cfg, "providers");
    json_t *routes = json_object_get(cfg, "routes");
    size_t count = json_object_size(providers);
    const char **ids = count ? calloc(count, sizeof(*ids)) : NULL;
    if (count && !ids)
        return NULL;

    json_t *out = json_array();
    json_t *result = NULL, *targets = json_object();
    if (!out || !targets)
        goto done;

    if (count) {
        size_t i = 0;
        for (void *it = json_object_iter(providers); it; it = json_object_iter_next(providers, it))
            ids[i++] = json_object_iter_key(it);
        qsort(ids, count, sizeof(*ids), compare_provider_ids);
    }
    for (size_t i = 0; i < count; ++i) {
        json_t *visible = discovery_routes(routes, grants, ids[i]);
        if (!visible)
            goto done;
        if (json_array_size(visible)) {
            json_t *provider = json_pack(
                "{s:s,s:s,s:O}", "id", ids[i], "family",
                !strcmp(js_text(json_object_get(providers, ids[i]), "family"), "classification")
                    ? "classification"
                    : "inference",
                "routes", visible);
            json_decref(visible);
            if (!provider || json_array_append_new(out, provider))
                goto done;
        } else {
            json_decref(visible);
        }
    }
    size_t i;
    json_t *provider;
    if (caps & PROXY_CAP_ON_REFUSAL) {
        json_array_foreach(out, i, provider) {
            if (strcmp(js_text(provider, "family"), "inference")) continue;
            size_t j;
            json_t *route;
            json_array_foreach(json_object_get(provider, "routes"), j, route) {
                // This listener accepts only ungated, static bearer inference presets.
                if (proxy_bearer_profile(js_text(route, "profile"))) {
                    if (json_object_set_new(targets, js_text(provider, "id"), json_true())) goto done;
                    break;
                }
            }
        }
    }
    json_array_foreach(out, i, provider) {
        json_t *source = json_object_get(providers, js_text(provider, "id"));
        if (!project_client(provider, json_object_get(source, "client"), caps, targets)) goto done;
    }
    result = json_pack("{s:I,s:O,s:o}", "revision", (json_int_t)rev, "providers", out, "defaults",
                       proxy_defaults(cfg, out));

done:
    json_decref(targets);
    json_decref(out);
    free(ids);
    return result;
}
