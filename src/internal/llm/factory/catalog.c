#include "internal/llm/factory/provider.h"

#include <stdarg.h>
#include <stdio.h>

// Leave space for the status byte added by the CLI bridge.
#define CATALOG_LIMIT (4u * 1024u * 1024u - 1u)

typedef struct {
    char *data;
    size_t len, cap;
} CatalogBuffer;

static int reserve(CatalogBuffer *b, size_t n) {
    if (n > CATALOG_LIMIT - b->len) return -1;
    size_t need = b->len + n + 1;
    if (need <= b->cap) return 0;
    size_t cap = b->cap ? b->cap : 256;
    while (cap < need) cap *= 2;
    char *p = realloc(b->data, cap);
    if (!p) return -1;
    b->data = p;
    b->cap = cap;
    return 0;
}

static int emit(const char *s, size_t n, void *opaque) {
    CatalogBuffer *b = opaque;
    if (reserve(b, n)) return -1;
    memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
    return 0;
}

static int line(CatalogBuffer *b, const char *fmt, ...) {
    va_list args, copy;
    va_start(args, fmt);
    va_copy(copy, args);
    int n = vsnprintf(NULL, 0, fmt, copy);
    va_end(copy);
    int rc = -1;
    if (n >= 0 && !reserve(b, (size_t)n) &&
            vsnprintf(b->data + b->len, b->cap - b->len, fmt, args) == n) {
        b->len += (size_t)n;
        rc = 0;
    }
    va_end(args);
    return rc;
}

static const char *str(json_t *v) {
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : NULL;
}

static const char *field(json_t *obj, const char *key) {
    return str(json_object_get(obj, key));
}

static int is_builtin(const char *name) {
    return strcmp(name, "openai_compatible") != 0 && provider_spec(name) != NULL;
}

static int disabled(json_t *entry) {
    return json_is_false(json_object_get(entry, "enabled"));
}

static int is_configured(json_t *entry) {
    return !disabled(entry) && json_is_true(json_object_get(entry, "configured"));
}

static int add_model(json_t *models, json_t *seen, json_t *v) {
    const char *id = str(v);
    if (!id || !provider_valid_model(id) || json_object_get(seen, id)) return 0;
    if (json_object_set_new(seen, id, json_true())) return -1;
    return json_array_append(models, v);
}

// Preserve indexed display order, applying the same allowlist as selection.
// Include explicit pins even when absent from the indexed catalog.
static json_t *model_list(json_t *entry) {
    json_t *models = json_array();
    json_t *seen = json_object();
    if (!models || !seen) goto fail;
    json_t *list = json_object_get(entry, "models");
    json_t *allowed = json_object_get(entry, "allowed_models");
    size_t i;
    json_t *v;
    if (json_array_size(list)) {
        json_array_foreach(list, i, v) {
            const char *id = str(v);
            if (id && provider_valid_model(id) && (!json_array_size(allowed) || provider_allowed(entry, id)) &&
                    add_model(models, seen, v)) goto fail;
        }
    } else {
        v = json_object_get(entry, "model");
        const char *id = str(v);
        if (id && provider_valid_model(id) && (!json_array_size(allowed) || provider_allowed(entry, id)) &&
                add_model(models, seen, v)) goto fail;
    }
    json_array_foreach(allowed, i, v) {
        if (add_model(models, seen, v)) goto fail;
    }
    json_decref(seen);
    return models;
fail:
    json_decref(seen);
    json_decref(models);
    return NULL;
}

static json_t *provider_info(const char *name, json_t *entry) {
    const char *type = field(entry, "type");
    const ProviderSpec *spec = type ? provider_spec(type) : NULL;
    if (!spec) return NULL;
    int builtin = is_builtin(name);
    int configured = is_configured(entry);
    const char *credential = spec->credential;
    int requires_key = credential && !strcmp(credential, "api_key");
    // Compatible endpoints may accept an API key but can also run without one.
    if (!strcmp(type, "openai_compatible")) {
        credential = "api_key";
        requires_key = 0;
    }
    if (!credential) return NULL;
    json_t *info = json_pack("{s:s,s:s,s:s,s:b,s:b,s:b,s:b}",
                            "name", name, "type", type, "credential", credential,
                            "requires_key", requires_key, "supports_list_models", !!spec->list,
                            "configured", configured, "is_builtin", builtin);
    if (!info) return NULL;
    if (strstr(type,"-bin")) {
        int gated = !strcmp(type,"cursor-bin") || !strcmp(type,"vibe-bin") || strcmp(name,type);
        const char *mode = gated ? "catalog only" :
                           !strcmp(type,"agy-bin") ? "direct or proxy, ask/chat with Blood tools" :
                           !strcmp(type,"claude-bin") ? "direct or proxy, ask/chat with Blood tools" :
                           "proxy only, explicit -p, no tools";
        if(json_object_set_new(info,"inference",json_string(mode)) ||
           json_object_set_new(info,"supports_list_models",json_false()))goto fail;
    }
    // The index does not distinguish config, environment, or delegated state
    // for built-ins. Never probe or claim an authenticated login here.
    if ((builtin && spec->env && *spec->env && strcmp(type, "ollama") &&
         json_object_set_new(info, "env_var", json_string(spec->env))) ||
        (configured && !builtin &&
         json_object_set_new(info, "configured_via", json_string("config"))) ||
        (disabled(entry) && json_object_set_new(info, "disabled", json_true()))) goto fail;
    json_t *models = model_list(entry);
    if (!models) goto fail;
    int rc = json_array_size(models) ? json_object_set(info, "models", models) : 0;
    json_decref(models);
    if (rc) goto fail;
    return info;
fail:
    json_decref(info);
    return NULL;
}

static int details_text(CatalogBuffer *b, json_t *info) {
    const char *env = field(info, "env_var");
    const char *restriction = field(info,"inference");
    if (restriction && line(b,"Inference: %s\n",restriction)) return -1;
    const char *state = json_is_true(json_object_get(info, "configured")) ?
                        "yes (credentials and connectivity not verified)" : "no";
    if (json_is_true(json_object_get(info, "disabled"))) state = "no (disabled)";
    if (line(b, "Provider: %s\n  Type:           %s\n  Credential:     %s\n",
             field(info, "name"), field(info, "type"), field(info, "credential")) ||
        (env && line(b, "  Env variable:   %s\n", env)) ||
        line(b, "  Requires key:   %s\n  List models:    %s\n  Configured:     %s\n",
             json_is_true(json_object_get(info, "requires_key")) ? "yes" : "no",
             json_is_true(json_object_get(info, "supports_list_models")) ? "yes" : "no",
             state)) return -1;
    json_t *models = json_object_get(info, "models");
    if (json_array_size(models) && line(b, "\n  Known models:\n")) return -1;
    size_t i;
    json_t *v;
    json_array_foreach(models, i, v) {
        if (line(b, "    %s\n", str(v))) return -1;
    }
    return 0;
}

static int list_text(CatalogBuffer *b, json_t *providers, int configured) {
    if (!json_array_size(providers)) {
        return line(b, "%s\n", configured ? "No configured providers found." : "No providers found.");
    }
    if (line(b, "PROVIDER\tTYPE\tKIND\tSTATUS\n")) return -1;
    size_t i;
    json_t *info;
    json_array_foreach(providers, i, info) {
        const char *state = json_is_true(json_object_get(info, "disabled")) ? "disabled" :
                            json_is_true(json_object_get(info, "configured")) ? "configured" :
                            "not marked configured";
        if (line(b, "%s\t%s\t%s\t%s\n", field(info, "name"), field(info, "type"),
                 json_is_true(json_object_get(info, "is_builtin")) ? "built-in" : "custom",
                 field(info,"inference") ? field(info,"inference") : state)) return -1;
    }
    return line(b, "\nConfigured does not verify connectivity or credentials.\n"
                   "Details: term-llm providers <name>\n"
                   "Models:  term-llm models --provider <name>\n");
}

static int compare_names(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

char *provider_catalog(json_t *index, const char *name, int builtin, int configured, int as_json) {
    if (!json_is_object(index)) return NULL;
    json_t *output = NULL;
    const char **names = NULL;
    CatalogBuffer b = {0};
    int detail = name && *name;
    if (detail) {
        // Like Go, a named lookup takes precedence over the list filters.
        if (!provider_valid_name(name) || !strcmp(name, "openai_compatible")) return NULL;
        output = provider_info(name, json_object_get(index, name));
    } else {
        size_t count = json_object_size(index), n = 0;
        if (count > CATALOG_LIMIT / sizeof(*names)) return NULL;
        names = count ? malloc(count * sizeof(*names)) : NULL;
        if (count && !names) return NULL;
        const char *key;
        json_t *entry;
        json_object_foreach(index, key, entry) {
            if (!provider_valid_name(key) || strcmp(key, "openai_compatible") == 0 ||
                (builtin && !is_builtin(key)) || (configured && !is_configured(entry))) continue;
            names[n++] = key;
        }
        if (n > 1) qsort(names, n, sizeof(*names), compare_names);
        output = json_array();
        if (!output) goto fail;
        for (size_t i = 0; i < n; i++) {
            json_t *info = provider_info(names[i], json_object_get(index, names[i]));
            if (!info || json_array_append_new(output, info)) goto fail;
        }
    }
    if (!output) goto fail;
    if (as_json) {
        if (json_dump_callback(output, emit, &b, JSON_INDENT(2)) || emit("\n", 1, &b)) goto fail;
    } else if (detail ? details_text(&b, output) : list_text(&b, output, configured)) {
        goto fail;
    }
    json_decref(output);
    free(names);
    return b.data;
fail:
    json_decref(output);
    free(names);
    free(b.data);
    return NULL;
}
