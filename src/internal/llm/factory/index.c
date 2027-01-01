#include "internal/llm/factory/provider.h"

// Bound both the work on untrusted config and the public JSON size.
enum {
    INDEX_NAME_MAX = 128,
    INDEX_MODEL_MAX = 256,
    INDEX_MODELS_MAX = 64,
    INDEX_CUSTOM_MAX = 64,
    INDEX_SCAN_MAX = 1024
};

static const char generic_type[] = "openai_compatible";
extern int pv_delegated_mode(json_t *, const char *);

static const char *index_string(json_t *value, size_t max)
{
    const char *s = json_string_value(value);
    size_t len = json_string_length(value);
    if (!s || len > max || memchr(s, '\0', len)) return NULL;
    return s;
}

static const char *index_model(json_t *value)
{
    const char *s = index_string(value, INDEX_MODEL_MAX);
    if (!s || !*s || !pv_valid_model(s) || strstr(s, "://") || !strncmp(s, "//", 2))
        return NULL;
    // Public model identifiers are single tokens, not URLs, globs or text.
    for (const unsigned char *p = (const unsigned char *)s; *p; ++p) {
        if (*p <= ' ' || *p >= 127 || strchr("\"\\?*#", *p)) return NULL;
    }
    return s;
}

static json_t *index_models(json_t *value, bool policy, bool *enabled)
{
    json_t *out = json_array();
    if (!out) return NULL;
    size_t count = json_array_size(value);
    if (policy && value && !json_is_null(value) &&
        (!json_is_array(value) || count > INDEX_MODELS_MAX)) {
        // An invalid/truncated allowlist must not become an unrestricted one.
        *enabled = false;
        return out;
    }
    for (size_t i = 0; i < count && i < INDEX_MODELS_MAX; ++i) {
        json_t *item = json_array_get(value, i);
        if (!policy && json_is_object(item)) {
            json_t *id = json_object_get(item, "id");
            item = !id || (json_is_string(id) && !json_string_length(id))
                       ? json_object_get(item, "alias") : id;
        }
        const char *s = index_model(item);
        if (!s) {
            if (policy) *enabled = false;
            continue;
        }
        if (json_array_append_new(out, json_string(s))) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

// Named custom endpoints default to openai_compatible, like InferProviderType.
static const PvSpec *index_spec(json_t *block, const PvSpec *builtin)
{
    json_t *value = json_object_get(block, "type");
    if (!value || json_is_null(value)) return builtin;
    const char *type = index_string(value, INDEX_NAME_MAX);
    if (!type) return NULL;
    return *type ? pv_spec(type) : builtin;
}

static bool index_configured(const PvSpec *spec, bool declared)
{
    if (declared || !strcmp(spec->wire, "chatgpt")) return true;
    // Presence is metadata only; don't inspect the value or probe availability.
    if (spec->env && *spec->env && getenv(spec->env) != NULL) return true;
    if (!strcmp(spec->name, "ollama")) return getenv("OLLAMA_HOST") != NULL;
    if (!strcmp(spec->name, "vllm")) return getenv("VLLM_API_KEY") != NULL;
    return false;
}

// Go bootstrap.modelInputBudget: project only numeric display metadata from
// this request's provider snapshot. No network, guesses or policy changes.
static json_int_t index_positive(json_t *block, const char *key, json_int_t fallback)
{
    const char *s = index_string(json_object_get(block, key), 10);
    if (!s || !*s) return fallback;
    json_int_t n = 0;
    for (; *s; ++s) {
        if (*s < '0' || *s > '9') return fallback;
        n = n * 10 + (*s - '0');
    }
    return n > 0 ? n : fallback;
}

static void index_budgets(json_t *entry, json_t *block)
{
    json_int_t window = index_positive(block, "context_window", 0);
    json_int_t output = index_positive(block, "max_output_tokens", 0);
    json_t *limits = json_object(), *items = json_object_get(block, "models");
    const char *model = index_model(json_object_get(block, "model"));
    if (!limits) return;
    if (model && window > output)
        json_object_set_new(limits, model, json_integer(window - output));
    for (size_t i = 0; i < json_array_size(items) && i < INDEX_MODELS_MAX; i++) {
        json_t *item = json_array_get(items, i);
        json_int_t w = index_positive(item, "context_window", window);
        json_int_t o = index_positive(item, "max_output_tokens", output);
        const char *keys[] = {index_model(item), index_model(json_object_get(item, "id")),
                              index_model(json_object_get(item, "alias"))};
        for (size_t j = 0; j < 3; ++j) {
            if (!keys[j]) continue;
            if (w > o) json_object_set_new(limits, keys[j], json_integer(w - o));
            else json_object_del(limits, keys[j]);
        }
    }
    if (json_object_size(limits)) json_object_set_new(entry, "input_budgets", limits);
    else json_decref(limits);
}

static int index_add(json_t *index, const char *name, json_t *block, const PvSpec *spec,
                     const PvSpec *named_direct, bool named_scoped)
{
    json_t *flag = json_object_get(block, "enabled");
    bool enabled = !flag || json_is_null(flag) || json_is_true(flag);
    json_t *raw_model = json_object_get(block, "model");
    const char *model = index_model(raw_model);
    if (!model && !strcmp(spec->name, "zen") && (!strcmp(name, "zen") || named_direct)) {
        model = zen_direct_config_model(index_string(raw_model, INDEX_MODEL_MAX));
        // A non-ID spelling cannot match a restricted named profile's exact list.
        if (model && named_direct && json_array_size(json_object_get(block, "allowed_models")))
            model = "";
    }
    // Scoped aliases require a model from their exact YAML block or an
    // explicit selector. The canonical registry default belongs to its key.
    if (!model && (named_scoped || (named_direct && !strcmp(spec->name, "opencode-go")))) model = "";
    if (!model) model = spec->model ? spec->model : "";

    json_t *models = index_models(json_object_get(block, "models"), false, &enabled);
    json_t *allowed = index_models(json_object_get(block, "allowed_models"), true, &enabled);
    json_t *entry = models && allowed
        ? json_pack("{s:s,s:s,s:b,s:b,s:s,s:O,s:O}",
                    "type", spec->name, "model", model,
                    "configured", index_configured(spec, block != NULL),
                    "enabled", enabled, "wire", spec->wire,
                    "models", models, "allowed_models", allowed)
        : NULL;
    json_decref(models);
    json_decref(allowed);
    if (!entry) return -1;
    if ((named_direct && json_object_set_new(entry, "b8k_direct_family", json_string(named_direct->name))) ||
        (named_scoped && !strcmp(spec->name, "openai") &&
         json_object_set_new(entry, "b8t_scoped_openai", json_true())) ||
        (named_scoped && !strcmp(spec->name, "zen") &&
         json_object_set_new(entry, "b8u_scoped_zen", json_true()))) {
        json_decref(entry);
        return -1;
    }
    if (block && strcmp(spec->wire, "chatgpt")) index_budgets(entry, block);
    return json_object_set_new(index, name, entry);
}

json_t *pv_index(json_t *root)
{
    json_t *index = json_object();
    if (!index) return NULL;
    json_t *providers = json_object_get(root, "providers");

    // Always visit the builtins regardless of where custom blocks appear.
    for (const PvSpec *builtin = pv_specs; builtin->name; ++builtin) {
        if (!strcmp(builtin->name, generic_type)) continue;
        json_t *block = json_object_get(providers, builtin->name);
        if (block && !json_is_null(block) && !json_is_object(block)) continue;
        const PvSpec *spec = index_spec(block, builtin);
        if (spec && index_add(index, builtin->name, block, spec, NULL, false)) goto fail;
    }

    size_t scanned = 0, custom = 0;
    for (void *it = json_object_iter(providers); it && scanned < INDEX_SCAN_MAX &&
         custom < INDEX_CUSTOM_MAX; it = json_object_iter_next(providers, it), ++scanned) {
        const char *name = json_object_iter_key(it);
        size_t len = json_object_iter_key_len(it);
        if (!len || len > INDEX_NAME_MAX || memchr(name, '\0', len) ||
            !pv_valid_name(name) || !strcmp(name, generic_type) || pv_spec(name)) continue;
        json_t *block = json_object_iter_value(it);
        if (!json_is_object(block)) continue;
        const PvSpec *spec = index_spec(block, pv_spec(generic_type));
        if (!spec) continue;
        const PvSpec *direct = named_direct_spec(root, name);
        bool scoped = oc_named_scoped_spec(root, name) == spec ||
                      (!strcmp(spec->name, "zen") && zen_named_scoped(root, name));
        if (!strcmp(spec->name, "openai") && delegated_scoped_kind(root, name) &&
            pv_delegated_mode(root, name) == 1 && pv_uses_sdk(root, name) == 1) scoped = true;
        if (index_add(index, name, block, spec, direct, scoped)) goto fail;
        ++custom;
    }
    // Metadata only: membership never grants permission or probes a service.
    json_t *proxy=json_object_get(root,"proxy"),*names=json_object_get(proxy,"providers");
    if(json_string_length(json_object_get(proxy,"url")) && json_string_length(json_object_get(proxy,"token"))){
        const char *key;json_t *item;
        json_object_foreach(index,key,item){
            json_t *scope=names?names:json_object_get(proxy,"direct"),*v;size_t i;int listed=0;
            json_array_foreach(scope,i,v)if(json_is_string(v)&&!strcmp(json_string_value(v),key))listed=1;
            if(names?listed:!listed)json_object_set_new(item,"configured",json_true());
        }
    }
    return index;

fail:
    json_decref(index);
    return NULL;
}
