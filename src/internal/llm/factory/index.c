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
extern int provider_delegated_mode(json_t *, const char *);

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
    if (!s || !*s || !provider_valid_model(s) || strstr(s, "://") || !strncmp(s, "//", 2))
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
static const ProviderSpec *index_spec(json_t *block, const ProviderSpec *builtin)
{
    json_t *value = json_object_get(block, "type");
    if (!value || json_is_null(value)) return builtin;
    const char *type = index_string(value, INDEX_NAME_MAX);
    if (!type) return NULL;
    return *type ? provider_spec(type) : builtin;
}

static bool index_configured(const ProviderSpec *spec, bool declared)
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

// Project only bounded selectors, never endpoints or credential values.
static int index_fast_target(json_t *entry, json_t *block, const ProviderSpec *spec)
{
    const char *keys[] = {"fast_provider", "fast_model"};
    for (size_t i = 0; i < sizeof(keys) / sizeof(*keys); ++i) {
        json_t *value = json_object_get(block, keys[i]);
        const char *text = index_string(value, INDEX_MODEL_MAX);
        if (!text || !*text) continue;
        size_t skip, end = 0;
        while ((skip = provider_go_space((const unsigned char *)text)) != 0) text += skip;
        for (size_t j = 0; text[j];) {
            skip = provider_go_space((const unsigned char *)text + j);
            if (skip) j += skip;
            else end = ++j;
        }
        if (!end) continue;
        char clean[INDEX_MODEL_MAX + 1];
        memcpy(clean, text, end);
        clean[end] = '\0';
        if (i == 0 ? !provider_valid_name(clean) : !provider_valid_model(clean)) continue;
        if (json_object_set_new(entry, keys[i], json_string(clean))) return -1;
    }
    const char *url = json_string_value(json_object_get(block, "url"));
    const char *base = json_string_value(json_object_get(block, "base_url"));
    bool stock = !url || !*url;
    if (stock && base && *base) {
        size_t n = strlen(base);
        while (n && base[n-1] == '/') --n;
        const char *ollama = "http://127.0.0.1:11434";
        stock = !strcmp(spec->name, "ollama") && n == strlen(ollama) && !memcmp(base, ollama, n);
    }
    return json_object_set_new(entry, "stock_fast", json_boolean(stock));
}

// Expose only bounded identifiers from the configured catalog to the picker.
static void index_model_controls(json_t *entry, json_t *block)
{
    const char *display = index_string(json_object_get(block, "display_name"), 256);
    if (display && *display) json_object_set_new(entry, "display_name", json_string(display));
    const char *account = index_string(json_object_get(block, "account"), 256);
    if (account && *account) json_object_set_new(entry, "account", json_string(account));
    const char *tier = index_string(json_object_get(block, "service_tier"), 64);
    if (tier && *tier) {
        bool token = true;
        for (const unsigned char *p = (const unsigned char *)tier; *p; ++p)
            if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
                  (*p >= '0' && *p <= '9') || *p == '_' || *p == '-')) token = false;
        if (token) json_object_set_new(entry, "service_tier", json_string(tier));
    }
    json_t *models = json_object_get(block, "models"), *efforts = json_object(), *aliases = json_array();
    if (!efforts || !aliases) { json_decref(efforts); json_decref(aliases); return; }
    for (size_t i = 0; i < json_array_size(models) && i < INDEX_MODELS_MAX; ++i) {
        json_t *row = json_array_get(models, i);
        const char *alias = index_model(json_object_get(row, "alias"));
        const char *id = index_model(json_object_get(row, "id"));
        if (alias) json_array_append_new(aliases, json_string(alias));
        json_t *source = json_object_get(row, "reasoning_efforts"), *levels = json_array();
        if (!levels) continue;
        for (size_t j = 0; j < json_array_size(source) && j < 16; ++j) {
            const char *level = index_model(json_array_get(source, j));
            if (level && strlen(level) <= 24) json_array_append_new(levels, json_string(level));
        }
        const char *fallback = index_model(json_object_get(row, "default_reasoning_effort"));
        if (json_array_size(levels)) {
            json_t *value = json_pack("{s:O,s:s,s:s}", "levels", levels, "default", fallback ? fallback : "", "id", id ? id : "");
            if (value && id) json_object_set(efforts, id, value);
            if (value && alias) json_object_set(efforts, alias, value);
            json_decref(value);
        }
        json_decref(levels);
    }
    if (json_object_size(efforts)) json_object_set_new(entry, "model_efforts", efforts); else json_decref(efforts);
    if (json_array_size(aliases)) json_object_set_new(entry, "model_aliases", aliases); else json_decref(aliases);
}

static bool refusal_rules(json_t *root)
{
    const char *name;
    json_t *block, *row;
    json_object_foreach(json_object_get(root, "providers"), name, block) {
        (void)name;
        if (json_object_get(block, "on_refusal")) return true;
        size_t i;
        json_array_foreach(json_object_get(block, "models"), i, row)
            if (json_object_get(row, "on_refusal")) return true;
    }
    return json_string_length(json_object_get(json_object_get(root, "proxy"), "url")) > 0;
}

static bool index_env_set(const char *name)
{
    const char *value = getenv(name);
    size_t width;
    while (value && (width = provider_go_space((const unsigned char *)value)) != 0) value += width;
    return value && *value;
}

// What config/on_refusal.blood needs to check and choose a handover target.
// Left out of the index unless some provider can hand over.
static int index_refusal(json_t *root, json_t *entry, const char *name, json_t *block)
{
    const ProviderSpec *builtin = provider_spec(name);
    json_t *rows = json_array(), *info = json_pack("{s:b,s:b,s:s,s:s,s:b,s:o*}",
        "declared", block != NULL,
        "proxied", json_string_length(json_object_get(json_object_get(root, "proxy"), "url")) ||
                   json_string_length(json_object_get(json_object_get(block, "proxy"), "url")),
        "discovery", index_string(json_object_get(root, "provider_discovery"), 64) ?
                     json_string_value(json_object_get(root, "provider_discovery")) : "",
        "env", builtin && builtin->env ? builtin->env : "",
        "env_set", builtin && builtin->env && index_env_set(builtin->env), "models", rows);
    if (!info) return -1;
    json_t *global = json_object_get(root, "proxy");
    if (json_string_length(json_object_get(global, "url")) && json_string_length(json_object_get(global, "token")))
        json_object_set_new(info, "global", json_true());
    if (json_object_get(block, "models")) json_object_set_new(info, "local_models", json_true());
    if (json_object_get(block, "model")) json_object_set_new(info, "local_model", json_true());
    json_t *rule = json_object_get(block, "on_refusal"), *row;
    if (rule && !json_is_null(rule)) json_object_set(info, "rule", rule);
    size_t i;
    json_array_foreach(json_object_get(block, "models"), i, row) {
        if (i >= INDEX_MODELS_MAX) break;
        if (json_is_string(row)) {
            const char *id = index_model(row);
            if (id && json_array_append_new(rows, json_pack("{s:s,s:s,s:[],s:b}", "id", id, "alias", "", "efforts", "simple", 1))) {
                json_decref(info);return -1;
            }
            continue;
        }
        if (!json_is_object(row)) continue;
        const char *id = index_model(json_object_get(row, "id")), *alias = index_model(json_object_get(row, "alias"));
        json_t *efforts = json_array(), *value;
        size_t j;
        json_array_foreach(json_object_get(row, "reasoning_efforts"), j, value)
            if (index_string(value, 24)) json_array_append(efforts, value);
        json_t *item = json_pack("{s:s,s:s,s:o}", "id", id ? id : "", "alias", alias ? alias : "", "efforts", efforts);
        rule = json_object_get(row, "on_refusal");
        if (item && rule && !json_is_null(rule)) json_object_set(item, "rule", rule);
        if (json_array_append_new(rows, item)) { json_decref(info); return -1; }
    }
    return json_object_set_new(entry, "refusal", info);
}

// What shell completion needs from Go's loaded provider config. Every field is
// left out unless it applies, so the index of a plain config does not change.
static bool index_blank(json_t *value)
{
    const char *s = json_string_value(value);
    size_t width;
    while (s && (width = provider_go_space((const unsigned char *)s)) != 0) s += width;
    return !s || !*s;
}

// Go UsesEndpointModelCatalog: a custom endpoint defines its own model list.
static bool index_endpoint_catalog(const ProviderSpec *spec, json_t *block)
{
    const char *base = json_string_value(json_object_get(block, "base_url")), *public = NULL;
    bool headers = json_object_size(json_object_get(block, "headers")) > 0, blank = index_blank(json_object_get(block, "base_url"));
    if (!strcmp(spec->name, generic_type) || !strcmp(spec->name, "vllm")) return true;
    if (!strcmp(spec->name, "opencode-go")) return headers;
    if (!strcmp(spec->name, "openai")) {
        public = "https://api.openai.com/v1";
        if (blank) base = getenv("OPENAI_BASE_URL");
    } else if (!strcmp(spec->name, "anthropic")) {
        public = "https://api.anthropic.com";
        if (blank) base = getenv("ANTHROPIC_BASE_URL");
    } else if (!strcmp(spec->name, "openrouter")) {
        if (headers) return true;
        public = "https://openrouter.ai/api/v1";
    } else {
        static const char *const scoped[] = {"venice", "zen", "xai", "nearai", "sambanova", "obscurify"};
        for (size_t i = 0; i < sizeof scoped / sizeof *scoped; ++i)
            if (!strcmp(spec->name, scoped[i])) return headers || !blank;
        return false;
    }
    size_t n = base ? strlen(base) : 0;
    while (n && base[n - 1] == '/') --n;
    return n && (n != strlen(public) || memcmp(base, public, n));
}

// Go lists every entry by its alias or ID, then each declared effort variant.
// Aliases map to the ID the provider receives.
static void index_model_names(json_t *entry, json_t *block)
{
    json_t *rows = json_object_get(block, "models"), *names = json_array(), *upstream = json_object();
    size_t count = json_array_size(rows);
    bool objects = false;
    if (count > INDEX_MODELS_MAX) count = INDEX_MODELS_MAX;
    for (size_t i = 0; names && upstream && i < 2 * count; ++i) {
        json_t *row = json_array_get(rows, i % count);
        bool object = json_is_object(row);
        const char *id = index_model(object ? json_object_get(row, "id") : row);
        const char *alias = object ? index_model(json_object_get(row, "alias")) : NULL;
        const char *name = alias ? alias : id;
        if (!name) continue;
        if (i < count) {
            json_array_append_new(names, json_string(name));
            if (alias && id) json_object_set_new(upstream, alias, json_string(id));
            objects = objects || object;
            continue;
        }
        json_t *efforts = object ? json_object_get(row, "reasoning_efforts") : NULL;
        for (size_t j = 0; j < json_array_size(efforts) && j < 16; ++j) {
            const char *level = index_model(json_array_get(efforts, j));
            char full[INDEX_MODEL_MAX + 32], target[INDEX_MODEL_MAX + 32];
            if (!level || strlen(level) > 24) continue;
            snprintf(full, sizeof full, "%s-%s", name, level);
            snprintf(target, sizeof target, "%s-%s", id ? id : name, level);
            json_array_append_new(names, json_string(full));
            if (alias && id) json_object_set_new(upstream, full, json_string(target));
        }
    }
    if (objects) json_object_set(entry, "model_names", names);
    if (json_object_size(upstream)) json_object_set(entry, "upstream", upstream);
    json_decref(names);
    json_decref(upstream);
}

static void index_completion(json_t *entry, json_t *block, const ProviderSpec *spec, bool builtin)
{
    if (index_endpoint_catalog(spec, block)) json_object_set_new(entry, "endpoint_catalog", json_true());
    // Go gives no default model to these built-ins or to a named provider.
    bool bare = !strcmp(spec->name, "ollama") || !strcmp(spec->name, "agy-bin") || !strcmp(spec->name, "copilot");
    if ((!builtin || bare) && index_blank(json_object_get(block, "model")))
        json_object_set_new(entry, "model_unset", json_true());
    if (!block) return;
    if (!index_blank(json_object_get(block, "base_url"))) json_object_set_new(entry, "custom_base", json_true());
    if (json_object_size(json_object_get(block, "headers"))) json_object_set_new(entry, "custom_headers", json_true());
    const char *reasoning = index_string(json_object_get(block, "reasoning"), 16);
    if (json_is_true(json_object_get(block, "reasoning"))) reasoning = "true";
    if (reasoning && *reasoning) json_object_set_new(entry, "reasoning", json_string(reasoning));
    index_model_names(entry, block);
}

static int index_add(json_t *index, const char *name, json_t *block, const ProviderSpec *spec,
                     const ProviderSpec *named_direct, bool named_scoped)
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
    if ((named_direct && json_object_set_new(entry, "direct_family", json_string(named_direct->name))) ||
        (named_scoped && !strcmp(spec->name, "openai") &&
         json_object_set_new(entry, "scoped_openai", json_true())) ||
        (named_scoped && !strcmp(spec->name, "zen") &&
         json_object_set_new(entry, "scoped_zen", json_true()))) {
        json_decref(entry);
        return -1;
    }
    if (index_fast_target(entry, block, spec)) { json_decref(entry); return -1; }
    if (block) index_model_controls(entry, block);
    index_completion(entry, block, spec, provider_spec(name) != NULL);
    if (block && strcmp(spec->wire, "chatgpt")) index_budgets(entry, block);
    return json_object_set_new(index, name, entry);
}

json_t *provider_index(json_t *root)
{
    json_t *index = json_object();
    if (!index) return NULL;
    json_t *providers = json_object_get(root, "providers");

    // Always visit the builtins regardless of where custom blocks appear.
    for (const ProviderSpec *builtin = provider_specs; builtin->name; ++builtin) {
        if (!strcmp(builtin->name, generic_type)) continue;
        json_t *block = json_object_get(providers, builtin->name);
        if (block && !json_is_null(block) && !json_is_object(block)) continue;
        const ProviderSpec *spec = index_spec(block, builtin);
        if (spec && index_add(index, builtin->name, block, spec, NULL, false)) goto fail;
    }

    size_t scanned = 0, custom = 0;
    for (void *it = json_object_iter(providers); it && scanned < INDEX_SCAN_MAX &&
         custom < INDEX_CUSTOM_MAX; it = json_object_iter_next(providers, it), ++scanned) {
        const char *name = json_object_iter_key(it);
        size_t len = json_object_iter_key_len(it);
        if (!len || len > INDEX_NAME_MAX || memchr(name, '\0', len) ||
            !provider_valid_name(name) || !strcmp(name, generic_type) || provider_spec(name)) continue;
        json_t *block = json_object_iter_value(it);
        if (!json_is_object(block)) continue;
        const ProviderSpec *spec = index_spec(block, provider_spec(generic_type));
        if (!spec) continue;
        const ProviderSpec *direct = named_direct_spec(root, name);
        bool scoped = opencode_named_scoped_spec(root, name) == spec ||
                      (!strcmp(spec->name, "zen") && zen_named_scoped(root, name));
        if (!strcmp(spec->name, "openai") && delegated_scoped_kind(root, name) &&
            provider_delegated_mode(root, name) == 1 && provider_uses_sdk(root, name) == 1) scoped = true;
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
    const char *mode = index_string(json_object_get(root, "provider_discovery"), 64);
    if (mode && *mode) {
        const char *name;
        json_t *entry;
        json_object_foreach(index, name, entry) {
            json_object_set_new(entry, "discovery", json_string(mode));
            if (json_object_get(providers, name)) json_object_set_new(entry, "declared", json_true());
        }
    }
    if (refusal_rules(root)) {
        const char *name;
        json_t *entry;
        json_object_foreach(index, name, entry)
            if (index_refusal(root, entry, name, json_object_get(providers, name))) goto fail;
    }
    return index;

fail:
    json_decref(index);
    return NULL;
}
