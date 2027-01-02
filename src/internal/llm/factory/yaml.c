#include "internal/llm/factory/provider.h"
#include <errno.h>
#include <math.h>
#include <yaml.h>

#define PROVIDER_YAML_LIMIT (1024u * 1024u)
#define PROVIDER_YAML_DEPTH 64u

// The event API exposes aliases, anchors and explicit tags before composition.
// Never compose YAML or expand anything in a scalar (including credentials).
typedef struct {
    yaml_parser_t parser;
    yaml_event_t event;
} ProviderYaml;

typedef enum {
    PROVIDER_ANY, PROVIDER_ROOT, PROVIDER_PROVIDERS, PROVIDER_PROVIDER, PROVIDER_ENV, PROVIDER_HEADERS, PROVIDER_MCP,
    PROVIDER_MODELS, PROVIDER_MODEL, PROVIDER_RESPONSES, PROVIDER_RESPONSE_FEATURE, PROVIDER_STALL_GUARD,
    PROVIDER_KEEPALIVE, PROVIDER_BOOL, PROVIDER_REFUSAL
} ProviderYamlScope;

static void provider_event_delete(yaml_event_t *event) {
    if (event->type == YAML_SCALAR_EVENT) {
        volatile unsigned char *p = event->data.scalar.value;
        for (size_t i = 0; i < event->data.scalar.length; ++i) p[i] = 0;
    }
    yaml_event_delete(event);
}

static bool provider_next(ProviderYaml *p) {
    provider_event_delete(&p->event);
    return yaml_parser_parse(&p->parser, &p->event) != 0;
}

static unsigned char provider_lower(unsigned char c) {
    return c >= 'A' && c <= 'Z' ? (unsigned char)(c + ('a' - 'A')) : c;
}

static bool provider_equal_fold(const unsigned char *s, size_t len, const char *word) {
    if (len != strlen(word)) return false;
    for (size_t i = 0; i < len; ++i) {
        if (provider_lower(s[i]) != (unsigned char)word[i]) return false;
    }
    return true;
}

static bool provider_scalar_clean(const yaml_event_t *event) {
    return event->type == YAML_SCALAR_EVENT && !event->data.scalar.anchor &&
           !event->data.scalar.tag &&
           !memchr(event->data.scalar.value, 0, event->data.scalar.length);
}

static char *provider_event_key(const yaml_event_t *event, ProviderYamlScope scope) {
    if (!provider_scalar_clean(event)) return NULL;
    const unsigned char *s = event->data.scalar.value;
    size_t n = event->data.scalar.length;
    if (!n || (n == 2 && !memcmp(s, "<<", 2))) return NULL;
    if (scope == PROVIDER_HEADERS) {
        // HTTP field names are ASCII tokens. Exclude whitespace so that
        // Go's header-name trimming cannot reveal an otherwise hidden duplicate.
        for (size_t i = 0; i < n; ++i) {
            unsigned char c = provider_lower(s[i]);
            if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  strchr("!#$%&'*+-.^_`|~", c))) return NULL;
        }
    }

    char *key = malloc(n + 1);
    if (!key) return NULL;
    if (scope == PROVIDER_ENV || scope == PROVIDER_MCP) {
        // Go retains spelling for provider subprocess env and MCP names.
        memcpy(key, s, n);
        key[n] = '\0';
        return key;
    }
    size_t j = 0;
    for (size_t i = 0; i < n; ++i) {
        // Go's Unicode lowercasing also folds these two code points to ASCII.
        // Do not let their spelling bypass the known-key or duplicate checks.
        if (n - i >= 2 && s[i] == 0xc4 && s[i + 1] == 0xb0) {
            key[j++] = 'i';
            ++i;
        } else if (n - i >= 3 && s[i] == 0xe2 && s[i + 1] == 0x84 && s[i + 2] == 0xaa) {
            key[j++] = 'k';
            i += 2;
        } else {
            key[j++] = (char)provider_lower(s[i]);
        }
    }
    key[j] = '\0';
    return key;
}

// on_refusal is the one setting whose YAML type matters: "off", false and null
// each mean something different. Resolve plain scalars as yaml.v3 does.
static json_t *provider_typed_scalar(const yaml_event_t *e) {
    const char *s = (const char *)e->data.scalar.value;
    size_t n = e->data.scalar.length;
    if (e->data.scalar.style == YAML_PLAIN_SCALAR_STYLE) {
        static const char *const nulls[] = {"", "~", "null", "Null", "NULL", NULL};
        static const char *const yes[] = {"true", "True", "TRUE", NULL}, *const no[] = {"false", "False", "FALSE", NULL};
        for (size_t i = 0; nulls[i]; ++i) if (!strcmp(s, nulls[i])) return json_null();
        for (size_t i = 0; yes[i]; ++i) if (!strcmp(s, yes[i])) return json_true();
        for (size_t i = 0; no[i]; ++i) if (!strcmp(s, no[i])) return json_false();
        if (strspn(s, "+-.0123456789eE") == n && strpbrk(s, "0123456789")) {
            char *end;
            errno = 0;
            long long whole = strtoll(s, &end, 10);
            if (!*end && !errno) return json_integer(whole);
            double real = strtod(s, &end);
            if (!*end && isfinite(real)) return json_real(real);
        }
    }
    return json_stringn(s, n);
}

static ProviderYamlScope provider_child(ProviderYamlScope scope, const char *key) {
    if (scope == PROVIDER_REFUSAL) return scope;
    if ((scope == PROVIDER_PROVIDER || scope == PROVIDER_MODEL) && !strcmp(key, "on_refusal")) return PROVIDER_REFUSAL;
    if (scope == PROVIDER_ROOT) {
        if (!strcmp(key, "providers")) return PROVIDER_PROVIDERS;
        if (!strcmp(key, "mcp")) return PROVIDER_MCP;
    } else if (scope == PROVIDER_PROVIDERS) {
        return PROVIDER_PROVIDER;
    } else if (scope == PROVIDER_PROVIDER) {
        static const char *const flags[] = {
            "enabled", "enable_hooks", "safe", "thinking_summaries", "use_websocket",
            "use_previous_response_id", "request_encrypted_reasoning", "use_native_search",
            "no_stream_options", "parse_reasoning", "include_reasoning", "think"
        };
        for (size_t i = 0; i < sizeof(flags) / sizeof(flags[0]); ++i) {
            if (!strcmp(key, flags[i])) return PROVIDER_BOOL;
        }
        if (!strcmp(key, "env")) return PROVIDER_ENV;
        if (!strcmp(key, "headers")) return PROVIDER_HEADERS;
        if (!strcmp(key, "models")) return PROVIDER_MODELS;
        if (!strcmp(key, "responses")) return PROVIDER_RESPONSES;
        if (!strcmp(key, "prompt_cache_keepalive")) return PROVIDER_KEEPALIVE;
    } else if (scope == PROVIDER_MODEL) {
        if (!strcmp(key, "parse_reasoning") || !strcmp(key, "include_reasoning")) return PROVIDER_BOOL;
    } else if (scope == PROVIDER_RESPONSES) {
        if (!strcmp(key, "multi_agent") || !strcmp(key, "programmatic_tool_calling")) {
            return PROVIDER_RESPONSE_FEATURE;
        }
    } else if (scope == PROVIDER_STALL_GUARD || scope == PROVIDER_KEEPALIVE || scope == PROVIDER_RESPONSE_FEATURE) {
        if (!strcmp(key, "enabled") || (scope == PROVIDER_STALL_GUARD && !strcmp(key, "shadow"))) {
            return PROVIDER_BOOL;
        }
    } else if (scope == PROVIDER_MCP) {
        return PROVIDER_MCP;
    }
    if ((scope == PROVIDER_PROVIDER || scope == PROVIDER_MODEL) && !strcmp(key, "stall_guard")) {
        return PROVIDER_STALL_GUARD;
    }
    return PROVIDER_ANY;
}

// On success, leave the current event at the end of the parsed node.
static json_t *provider_value(ProviderYaml *p, ProviderYamlScope scope, unsigned depth) {
    if (depth > PROVIDER_YAML_DEPTH) return NULL;
    const yaml_event_t *e = &p->event;
    if ((scope == PROVIDER_ROOT || scope == PROVIDER_PROVIDERS || scope == PROVIDER_PROVIDER) &&
        e->type != YAML_MAPPING_START_EVENT) return NULL;
    if (scope == PROVIDER_BOOL && e->type != YAML_SCALAR_EVENT) return NULL;

    if (e->type == YAML_SCALAR_EVENT) {
        if (!provider_scalar_clean(e)) return NULL;
        const unsigned char *s = e->data.scalar.value;
        size_t n = e->data.scalar.length;
        if (scope == PROVIDER_BOOL) {
            if (provider_equal_fold(s, n, "true") || provider_equal_fold(s, n, "t") || provider_equal_fold(s, n, "1")) {
                return json_true();
            }
            if (provider_equal_fold(s, n, "false") || provider_equal_fold(s, n, "f") || provider_equal_fold(s, n, "0")) {
                return json_false();
            }
            return NULL;
        }
        if (scope == PROVIDER_REFUSAL) return provider_typed_scalar(e);
        return json_stringn((const char *)s, n);
    }

    if (e->type == YAML_SEQUENCE_START_EVENT) {
        if (e->data.sequence_start.anchor || e->data.sequence_start.tag) return NULL;
        json_t *array = json_array();
        if (!array) return NULL;
        ProviderYamlScope item = scope == PROVIDER_MODELS ? PROVIDER_MODEL :
            (scope == PROVIDER_MCP || scope == PROVIDER_REFUSAL ? scope : PROVIDER_ANY);
        while (provider_next(p)) {
            if (p->event.type == YAML_SEQUENCE_END_EVENT) return array;
            json_t *child = provider_value(p, item, depth + 1);
            if (!child || json_array_append_new(array, child)) break;
        }
        json_decref(array);
        return NULL;
    }

    if (e->type != YAML_MAPPING_START_EVENT || e->data.mapping_start.anchor ||
        e->data.mapping_start.tag) return NULL;
    json_t *map = json_object();
    if (!map) return NULL;
    while (provider_next(p)) {
        if (p->event.type == YAML_MAPPING_END_EVENT) return map;
        char *key = provider_event_key(&p->event, scope);
        if (!key) break;
        json_t *child = NULL;
        if (!json_object_get(map, key) && provider_next(p)) {
            child = provider_value(p, provider_child(scope, key), depth + 1);
        }
        bool ok = child && json_object_set_new(map, key, child) == 0;
        free(key);
        if (!ok) break;
    }
    json_decref(map);
    return NULL;
}

json_t *provider_yaml(const uint8_t *data, size_t n) {
    if (n > PROVIDER_YAML_LIMIT || (n && (!data || memchr(data, 0, n)))) return NULL;
    ProviderYaml p = {0};
    if (!yaml_parser_initialize(&p.parser)) return NULL;
    yaml_parser_set_encoding(&p.parser, YAML_UTF8_ENCODING);
    yaml_parser_set_input_string(&p.parser, n ? data : (const uint8_t *)"", n);
    json_t *root = NULL;
    if (provider_next(&p) && p.event.type == YAML_STREAM_START_EVENT && provider_next(&p)) {
        if (p.event.type == YAML_STREAM_END_EVENT) {
            root = json_object();
        } else if (p.event.type == YAML_DOCUMENT_START_EVENT && provider_next(&p)) {
            if (provider_scalar_clean(&p.event) && p.event.data.scalar.length == 0 &&
                p.event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE) {
                root = json_object(); // Explicit but empty document.
            } else {
                root = provider_value(&p, PROVIDER_ROOT, 0);
            }
            if (root && (!provider_next(&p) || p.event.type != YAML_DOCUMENT_END_EVENT ||
                         !provider_next(&p) || p.event.type != YAML_STREAM_END_EVENT)) {
                json_decref(root);
                root = NULL;
            }
        }
    }
    provider_event_delete(&p.event);
    yaml_parser_delete(&p.parser);
    return root;
}

json_t *provider_entry(json_t *root, const char *name) {
    if (!name || !*name) return NULL;
    json_t *entry = json_object_get(json_object_get(root, "providers"), name);
    return json_is_object(entry) ? entry : NULL;
}
