#include "internal/llm/factory/provider.h"
#include <yaml.h>

#define PV_YAML_LIMIT (1024u * 1024u)
#define PV_YAML_DEPTH 64u

// The event API exposes aliases, anchors and explicit tags before composition.
// Never compose YAML or expand anything in a scalar (including credentials).
typedef struct {
    yaml_parser_t parser;
    yaml_event_t event;
} PvYaml;

typedef enum {
    PV_ANY, PV_ROOT, PV_PROVIDERS, PV_PROVIDER, PV_ENV, PV_HEADERS, PV_MCP,
    PV_MODELS, PV_MODEL, PV_RESPONSES, PV_RESPONSE_FEATURE, PV_STALL_GUARD,
    PV_KEEPALIVE, PV_BOOL
} PvYamlScope;

static void pv_event_delete(yaml_event_t *event) {
    if (event->type == YAML_SCALAR_EVENT) {
        volatile unsigned char *p = event->data.scalar.value;
        for (size_t i = 0; i < event->data.scalar.length; ++i) p[i] = 0;
    }
    yaml_event_delete(event);
}

static bool pv_next(PvYaml *p) {
    pv_event_delete(&p->event);
    return yaml_parser_parse(&p->parser, &p->event) != 0;
}

static unsigned char pv_lower(unsigned char c) {
    return c >= 'A' && c <= 'Z' ? (unsigned char)(c + ('a' - 'A')) : c;
}

static bool pv_equal_fold(const unsigned char *s, size_t len, const char *word) {
    if (len != strlen(word)) return false;
    for (size_t i = 0; i < len; ++i) {
        if (pv_lower(s[i]) != (unsigned char)word[i]) return false;
    }
    return true;
}

static bool pv_scalar_clean(const yaml_event_t *event) {
    return event->type == YAML_SCALAR_EVENT && !event->data.scalar.anchor &&
           !event->data.scalar.tag &&
           !memchr(event->data.scalar.value, 0, event->data.scalar.length);
}

static char *pv_key(const yaml_event_t *event, PvYamlScope scope) {
    if (!pv_scalar_clean(event)) return NULL;
    const unsigned char *s = event->data.scalar.value;
    size_t n = event->data.scalar.length;
    if (!n || (n == 2 && !memcmp(s, "<<", 2))) return NULL;
    if (scope == PV_HEADERS) {
        // HTTP field names are ASCII tokens. Exclude whitespace so that
        // Go's header-name trimming cannot reveal an otherwise hidden duplicate.
        for (size_t i = 0; i < n; ++i) {
            unsigned char c = pv_lower(s[i]);
            if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  strchr("!#$%&'*+-.^_`|~", c))) return NULL;
        }
    }

    char *key = malloc(n + 1);
    if (!key) return NULL;
    if (scope == PV_ENV || scope == PV_MCP) {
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
            key[j++] = (char)pv_lower(s[i]);
        }
    }
    key[j] = '\0';
    return key;
}

static PvYamlScope pv_child(PvYamlScope scope, const char *key) {
    if (scope == PV_ROOT) {
        if (!strcmp(key, "providers")) return PV_PROVIDERS;
        if (!strcmp(key, "mcp")) return PV_MCP;
    } else if (scope == PV_PROVIDERS) {
        return PV_PROVIDER;
    } else if (scope == PV_PROVIDER) {
        static const char *const flags[] = {
            "enabled", "enable_hooks", "safe", "thinking_summaries", "use_websocket",
            "use_previous_response_id", "request_encrypted_reasoning", "use_native_search",
            "no_stream_options", "parse_reasoning", "include_reasoning", "think"
        };
        for (size_t i = 0; i < sizeof(flags) / sizeof(flags[0]); ++i) {
            if (!strcmp(key, flags[i])) return PV_BOOL;
        }
        if (!strcmp(key, "env")) return PV_ENV;
        if (!strcmp(key, "headers")) return PV_HEADERS;
        if (!strcmp(key, "models")) return PV_MODELS;
        if (!strcmp(key, "responses")) return PV_RESPONSES;
        if (!strcmp(key, "prompt_cache_keepalive")) return PV_KEEPALIVE;
    } else if (scope == PV_MODEL) {
        if (!strcmp(key, "parse_reasoning") || !strcmp(key, "include_reasoning")) return PV_BOOL;
    } else if (scope == PV_RESPONSES) {
        if (!strcmp(key, "multi_agent") || !strcmp(key, "programmatic_tool_calling")) {
            return PV_RESPONSE_FEATURE;
        }
    } else if (scope == PV_STALL_GUARD || scope == PV_KEEPALIVE || scope == PV_RESPONSE_FEATURE) {
        if (!strcmp(key, "enabled") || (scope == PV_STALL_GUARD && !strcmp(key, "shadow"))) {
            return PV_BOOL;
        }
    } else if (scope == PV_MCP) {
        return PV_MCP;
    }
    if ((scope == PV_PROVIDER || scope == PV_MODEL) && !strcmp(key, "stall_guard")) {
        return PV_STALL_GUARD;
    }
    return PV_ANY;
}

// On success, leave the current event at the end of the parsed node.
static json_t *pv_value(PvYaml *p, PvYamlScope scope, unsigned depth) {
    if (depth > PV_YAML_DEPTH) return NULL;
    const yaml_event_t *e = &p->event;
    if ((scope == PV_ROOT || scope == PV_PROVIDERS || scope == PV_PROVIDER) &&
        e->type != YAML_MAPPING_START_EVENT) return NULL;
    if (scope == PV_BOOL && e->type != YAML_SCALAR_EVENT) return NULL;

    if (e->type == YAML_SCALAR_EVENT) {
        if (!pv_scalar_clean(e)) return NULL;
        const unsigned char *s = e->data.scalar.value;
        size_t n = e->data.scalar.length;
        if (scope == PV_BOOL) {
            if (pv_equal_fold(s, n, "true") || pv_equal_fold(s, n, "t") || pv_equal_fold(s, n, "1")) {
                return json_true();
            }
            if (pv_equal_fold(s, n, "false") || pv_equal_fold(s, n, "f") || pv_equal_fold(s, n, "0")) {
                return json_false();
            }
            return NULL;
        }
        return json_stringn((const char *)s, n);
    }

    if (e->type == YAML_SEQUENCE_START_EVENT) {
        if (e->data.sequence_start.anchor || e->data.sequence_start.tag) return NULL;
        json_t *array = json_array();
        if (!array) return NULL;
        PvYamlScope item = scope == PV_MODELS ? PV_MODEL : (scope == PV_MCP ? PV_MCP : PV_ANY);
        while (pv_next(p)) {
            if (p->event.type == YAML_SEQUENCE_END_EVENT) return array;
            json_t *child = pv_value(p, item, depth + 1);
            if (!child || json_array_append_new(array, child)) break;
        }
        json_decref(array);
        return NULL;
    }

    if (e->type != YAML_MAPPING_START_EVENT || e->data.mapping_start.anchor ||
        e->data.mapping_start.tag) return NULL;
    json_t *map = json_object();
    if (!map) return NULL;
    while (pv_next(p)) {
        if (p->event.type == YAML_MAPPING_END_EVENT) return map;
        char *key = pv_key(&p->event, scope);
        if (!key) break;
        json_t *child = NULL;
        if (!json_object_get(map, key) && pv_next(p)) {
            child = pv_value(p, pv_child(scope, key), depth + 1);
        }
        bool ok = child && json_object_set_new(map, key, child) == 0;
        free(key);
        if (!ok) break;
    }
    json_decref(map);
    return NULL;
}

json_t *pv_yaml(const uint8_t *data, size_t n) {
    if (n > PV_YAML_LIMIT || (n && (!data || memchr(data, 0, n)))) return NULL;
    PvYaml p = {0};
    if (!yaml_parser_initialize(&p.parser)) return NULL;
    yaml_parser_set_encoding(&p.parser, YAML_UTF8_ENCODING);
    yaml_parser_set_input_string(&p.parser, n ? data : (const uint8_t *)"", n);
    json_t *root = NULL;
    if (pv_next(&p) && p.event.type == YAML_STREAM_START_EVENT && pv_next(&p)) {
        if (p.event.type == YAML_STREAM_END_EVENT) {
            root = json_object();
        } else if (p.event.type == YAML_DOCUMENT_START_EVENT && pv_next(&p)) {
            if (pv_scalar_clean(&p.event) && p.event.data.scalar.length == 0 &&
                p.event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE) {
                root = json_object(); // Explicit but empty document.
            } else {
                root = pv_value(&p, PV_ROOT, 0);
            }
            if (root && (!pv_next(&p) || p.event.type != YAML_DOCUMENT_END_EVENT ||
                         !pv_next(&p) || p.event.type != YAML_STREAM_END_EVENT)) {
                json_decref(root);
                root = NULL;
            }
        }
    }
    pv_event_delete(&p.event);
    yaml_parser_delete(&p.parser);
    return root;
}

json_t *pv_entry(json_t *root, const char *name) {
    if (!name || !*name) return NULL;
    json_t *entry = json_object_get(json_object_get(root, "providers"), name);
    return json_is_object(entry) ? entry : NULL;
}
