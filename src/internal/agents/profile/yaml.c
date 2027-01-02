#define _GNU_SOURCE
#include "macos/compat.h"
#include <errno.h>
#include <jansson.h>
#include <locale.h>
#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <yaml.h>

#define PROFILE_YAML_INPUT (64u * 1024u)
#define PROFILE_YAML_PACKET (128u * 1024u)
#define PROFILE_YAML_DEPTH 32u
#define PROFILE_YAML_NODES 8192u

struct profile_yaml {
    yaml_parser_t parser;
    yaml_event_t event;
    size_t nodes;
    bool config;
    bool swarm_config;
    bool embed_config;
    bool transcribe_config;
    bool loop_config;
    bool share_config;
    bool route_override_present;
    const uint8_t *transcribe_name;
    size_t transcribe_name_len;
    bool proxy_present;
    bool text_scalar;
    size_t identity_depth;
    locale_t numeric;
};

static void profile_delete_event(yaml_event_t *ev) {
    // Unrelated config values are not projected and may contain credentials.
    if (ev->type == YAML_SCALAR_EVENT) {
        volatile yaml_char_t *s = ev->data.scalar.value;
        for (size_t i = 0; i < ev->data.scalar.length; ++i) s[i] = 0;
    }
    yaml_event_delete(ev);
}

static bool profile_next(struct profile_yaml *p) {
    profile_delete_event(&p->event);
    if (!yaml_parser_parse(&p->parser, &p->event)) return false;
    switch (p->event.type) {
    case YAML_SCALAR_EVENT:
        // The scanner has already validated UTF-8, but a quoted escape can
        // introduce a decoded NUL that was not present in the input buffer.
        if (memchr(p->event.data.scalar.value, 0, p->event.data.scalar.length)) return false;
        // fall through
    case YAML_ALIAS_EVENT:
    case YAML_MAPPING_START_EVENT:
    case YAML_SEQUENCE_START_EVENT:
        return ++p->nodes <= PROFILE_YAML_NODES;
    default:
        return true;
    }
}

static bool profile_implicit(const yaml_event_t *ev) {
    switch (ev->type) {
    case YAML_SCALAR_EVENT:
        return !ev->data.scalar.tag && !ev->data.scalar.anchor;
    case YAML_MAPPING_START_EVENT:
        return !ev->data.mapping_start.tag && !ev->data.mapping_start.anchor;
    case YAML_SEQUENCE_START_EVENT:
        return !ev->data.sequence_start.tag && !ev->data.sequence_start.anchor;
    default:
        return false;
    }
}

static bool profile_decimal(const char *s) {
    if (*s == '+' || *s == '-') ++s;
    size_t digits = strspn(s, "0123456789");
    s += digits;
    if (*s == '.') {
        ++s;
        size_t fraction = strspn(s, "0123456789");
        digits += fraction;
        s += fraction;
    }
    if (!digits) return false;
    if (*s == 'e' || *s == 'E') {
        ++s;
        if (*s == '+' || *s == '-') ++s;
        size_t exponent = strspn(s, "0123456789");
        if (!exponent) return false;
        s += exponent;
    }
    return !*s;
}

// libyaml emits events without implicit scalar resolution. Preserve quoted
// text; resolve the plain scalar types consumed by the profile config reader.
static json_t *profile_number(struct profile_yaml *p, const char *s, size_t len) {
    char *normalized = malloc(len + 1);
    if (!normalized) return NULL;
    size_t n = 0;
    for (size_t i = 0; i < len; ++i) {
        if (s[i] != '_') normalized[n++] = s[i];
    }
    normalized[n] = '\0';

    const bool negative = normalized[0] == '-';
    const char *digits = normalized;
    if (*digits == '+' || *digits == '-') ++digits;
    const char *alphabet = "0123456789";
    int base = 10;
    if (*digits == '0') {
        switch (digits[1]) {
        case 'x': case 'X': base = 16; alphabet = "0123456789abcdefABCDEF"; digits += 2; break;
        case 'o': case 'O': base = 8; alphabet = "01234567"; digits += 2; break;
        case 'b': case 'B': base = 2; alphabet = "01"; digits += 2; break;
        default:
            // yaml.v3 also accepts the original YAML octal spelling.
            if (digits[1] && digits[strspn(digits, "01234567")] == '\0') base = 8;
            break;
        }
    }

    json_t *value;
    if (*digits && digits[strspn(digits, alphabet)] == '\0') {
        errno = 0;
        unsigned long long magnitude = strtoull(digits, NULL, base);
        const uint64_t limit = (uint64_t)INT64_MAX + negative;
        if (errno || magnitude > limit) value = NULL;
        else if (magnitude == (uint64_t)INT64_MAX + 1u) value = json_integer(INT64_MIN);
        else value = json_integer(negative ? -(int64_t)magnitude : (int64_t)magnitude);
    } else if (profile_decimal(normalized)) {
        if (!p->numeric) p->numeric = newlocale(LC_NUMERIC_MASK, "C", (locale_t)0);
        value = NULL;
        if (p->numeric) {
            errno = 0;
            double real = strtod_l(normalized, NULL, p->numeric);
            if (!errno && isfinite(real)) value = json_real(real);
        }
    } else {
        value = json_stringn(s, len);
    }
    free(normalized);
    return value;
}

static bool profile_spelling(const char *s, const char *lower, const char *title, const char *upper) {
    return !strcmp(s, lower) || !strcmp(s, title) || !strcmp(s, upper);
}

static bool profile_text_safe(const char *s, size_t n) {
    // Retain normal text/line breaks but reject invisible control bytes even
    // when escaped. Callers, not this bridge, validate field-specific types.
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = (unsigned char)s[i];
        if ((c < 0x20 && c != '\n' && c != '\r' && c != '\t') || c == 0x7f ||
            (c == 0xc2 && i + 1 < n && (unsigned char)s[i + 1] >= 0x80 &&
             (unsigned char)s[i + 1] <= 0x9f)) return false;
    }
    return true;
}

static bool profile_plain_null(const yaml_event_t *event) {
    if (event->data.scalar.style != YAML_PLAIN_SCALAR_STYLE) return false;
    const char *s = (const char *)event->data.scalar.value;
    return !event->data.scalar.length || !strcmp(s, "~") || profile_spelling(s, "null", "Null", "NULL");
}

static json_t *profile_scalar(struct profile_yaml *p) {
    const char *s = (const char *)p->event.data.scalar.value;
    size_t n = p->event.data.scalar.length;
    if (!profile_text_safe(s, n)) return NULL;
    if (p->event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE) {
        if (profile_plain_null(&p->event)) return json_null();
        if (p->text_scalar) return json_stringn(s, n);
        if (profile_spelling(s, "true", "True", "TRUE")) return json_true();
        if (profile_spelling(s, "false", "False", "FALSE")) return json_false();
        const char *digit = s + (*s == '+' || *s == '-');
        if (profile_spelling(digit, ".inf", ".Inf", ".INF") ||
            profile_spelling(digit, ".nan", ".NaN", ".NAN")) return NULL;
        if ((*digit >= '0' && *digit <= '9') || *digit == '.') return profile_number(p, s, n);
    }
    return json_stringn(s, n);
}

// Outside the projection, only bound and advance the stream. The legacy
// config reader remains responsible for the meaning of those fields.
static bool profile_skip(struct profile_yaml *p, size_t depth) {
    size_t open = 0;
    do {
        switch (p->event.type) {
        case YAML_MAPPING_START_EVENT:
        case YAML_SEQUENCE_START_EVENT:
            ++open;
            if (depth + open > PROFILE_YAML_DEPTH) return false;
            break;
        case YAML_MAPPING_END_EVENT:
        case YAML_SEQUENCE_END_EVENT:
            if (!open) return false;
            --open;
            break;
        case YAML_SCALAR_EVENT:
        case YAML_ALIAS_EVENT:
            if (depth + open > PROFILE_YAML_DEPTH) return false;
            break;
        default:
            return false;
        }
        if (open && !profile_next(p)) return false;
    } while (open);
    return true;
}

enum profile_scope {
    PROFILE_FULL, PROFILE_CONFIG, PROFILE_PROVIDERS, PROFILE_CHATGPT, PROFILE_GUARDIAN, PROFILE_TOOLS,
    PROFILE_EMBED_ROOT, PROFILE_EMBED_SECTION, PROFILE_EMBED_PROVIDERS,
    PROFILE_EMBED_ENTRY, PROFILE_EMBED_HEADERS, PROFILE_EMBED_STRING,
    PROFILE_EMBED_CHAT_PROVIDERS, PROFILE_EMBED_CHAT_ENTRY, PROFILE_EMBED_DISCARD,
    PROFILE_TRANSCRIBE_ROOT, PROFILE_TRANSCRIBE_SECTION, PROFILE_TRANSCRIBE_PROVIDERS,
    PROFILE_TRANSCRIBE_ENTRY, PROFILE_TRANSCRIBE_HEADERS, PROFILE_TRANSCRIBE_STRING,
    PROFILE_SHARE_ROOT, PROFILE_SHARE_SECTION, PROFILE_SHARE_REASONING, PROFILE_SHARE_CHAT
};

static bool profile_transcribe_selected(const struct profile_yaml *p, const char *key) {
    return p->transcribe_name && p->transcribe_name_len == strlen(key) &&
        !memcmp(p->transcribe_name, key, p->transcribe_name_len);
}

static bool profile_select(struct profile_yaml *p, enum profile_scope scope,
                           const char *key, enum profile_scope *child) {
    *child = PROFILE_FULL;
    switch (scope) {
    case PROFILE_FULL: return true;
    case PROFILE_CONFIG:
        if (!strcmp(key, "agents") || !strcmp(key, "skills") || !strcmp(key, "memory")) return true;
        if (!p->swarm_config && !strcmp(key, "guardian")) {
            *child = PROFILE_GUARDIAN; // only what shell pre-approval reads
            return true;
        }
        if (!p->swarm_config && !strcmp(key, "tools")) {
            *child = PROFILE_TOOLS;
            return true;
        }
        if (!p->swarm_config || strcmp(key, "providers")) return false;
        *child = PROFILE_PROVIDERS;
        return true;
    case PROFILE_PROVIDERS:
        if (strcmp(key, "chatgpt")) return false;
        *child = PROFILE_CHATGPT;
        return true;
    case PROFILE_CHATGPT: return !strcmp(key, "allowed_models");
    case PROFILE_GUARDIAN: return !strcmp(key, "classify_all_shell");
    case PROFILE_TOOLS: return !strcmp(key, "max_tool_output_chars");
    case PROFILE_SHARE_ROOT:
        if (!strcmp(key, "share")) *child = PROFILE_SHARE_SECTION;
        else if (!strcmp(key, "reasoning")) *child = PROFILE_SHARE_REASONING;
        else if (!strcmp(key, "chat")) *child = PROFILE_SHARE_CHAT;
        return *child != PROFILE_FULL;
    case PROFILE_SHARE_SECTION:
        return !strcmp(key, "provider") || !strcmp(key, "command") || !strcmp(key, "timeout");
    case PROFILE_SHARE_CHAT:
        *child = PROFILE_SHARE_REASONING;
        return !strcmp(key, "reasoning");
    case PROFILE_SHARE_REASONING:
        return !strcmp(key, "raw") || !strcmp(key, "source");
    case PROFILE_TRANSCRIBE_ROOT:
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "proxy")) p->proxy_present = true;
        if (!strcmp(key, "providers")) {
            *child = PROFILE_TRANSCRIBE_PROVIDERS;
            return p->transcribe_name != NULL;
        }
        if (!p->transcribe_name && !strcmp(key, "transcription")) {
            *child = PROFILE_TRANSCRIBE_SECTION;
            return true;
        }
        return false;
    case PROFILE_TRANSCRIBE_SECTION:
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "provider") || !strcmp(key, "model")) *child = PROFILE_TRANSCRIBE_STRING;
        return *child != PROFILE_EMBED_DISCARD;
    case PROFILE_TRANSCRIBE_PROVIDERS:
        *child = profile_transcribe_selected(p, key) ? PROFILE_TRANSCRIBE_ENTRY : PROFILE_EMBED_CHAT_ENTRY;
        return *child == PROFILE_TRANSCRIBE_ENTRY;
    case PROFILE_TRANSCRIBE_ENTRY:
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "proxy")) p->proxy_present = true;
        // Loop requires a direct route. Project only key presence, even for
        // empty/null settings, and do not copy any of their values.
        if (p->loop_config && (!strcmp(key, "headers") || !strcmp(key, "api_key") || !strcmp(key, "url"))) {
            p->route_override_present = true;
            return false;
        }
        if (!strcmp(key, "headers")) *child = PROFILE_TRANSCRIBE_HEADERS;
        if (!strcmp(key, "type") || !strcmp(key, "url") || !strcmp(key, "base_url") ||
            (!strcmp(key, "api_key") && !profile_transcribe_selected(p, "local_whisper"))) {
            *child = PROFILE_TRANSCRIBE_STRING;
        }
        return *child != PROFILE_EMBED_DISCARD;
    case PROFILE_TRANSCRIBE_HEADERS:
    case PROFILE_TRANSCRIBE_STRING:
        *child = PROFILE_EMBED_DISCARD;
        return false;
    case PROFILE_EMBED_ROOT:
        // A scoped chat proxy can own the same base/path as a named embed
        // route. Do not send directly when either proxy policy is present.
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "proxy")) p->proxy_present = true;
        if (!strcmp(key, "providers")) *child = PROFILE_EMBED_CHAT_PROVIDERS;
        if (strcmp(key, "embed")) return false;
        *child = PROFILE_EMBED_SECTION;
        return true;
    case PROFILE_EMBED_SECTION:
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "provider")) *child = PROFILE_EMBED_STRING;
        if (!strcmp(key, "providers")) *child = PROFILE_EMBED_PROVIDERS;
        return *child != PROFILE_EMBED_DISCARD;
    case PROFILE_EMBED_PROVIDERS:
        *child = PROFILE_EMBED_ENTRY;
        return true;
    case PROFILE_EMBED_ENTRY:
        *child = PROFILE_EMBED_DISCARD;
        if (!strcmp(key, "headers")) *child = PROFILE_EMBED_HEADERS;
        if (!strcmp(key, "type") || !strcmp(key, "model") ||
            !strcmp(key, "base_url") || !strcmp(key, "api_key")) *child = PROFILE_EMBED_STRING;
        return *child != PROFILE_EMBED_DISCARD;
    case PROFILE_EMBED_HEADERS:
        *child = PROFILE_EMBED_STRING;
        return true;
    case PROFILE_EMBED_CHAT_PROVIDERS:
        *child = PROFILE_EMBED_CHAT_ENTRY;
        return false;
    case PROFILE_EMBED_CHAT_ENTRY:
        if (!strcmp(key, "proxy")) p->proxy_present = true;
        // fall through
    case PROFILE_EMBED_STRING:
    case PROFILE_EMBED_DISCARD:
        *child = PROFILE_EMBED_DISCARD;
        return false;
    }
    return false;
}

static bool profile_strict_key(struct profile_yaml *p, const char *key) {
    if (p->event.data.scalar.style != YAML_PLAIN_SCALAR_STYLE) return true;
    // Go may stringify resolved non-string map keys (e.g. 010 as 8).
    // Require explicit quoting for these instead of guessing their identity.
    if (strspn(key, "0123456789") == 4 && key[4] == '-' &&
        key[5] >= '0' && key[5] <= '9') return false;
    bool previous_text_scalar = p->text_scalar;
    p->text_scalar = false;
    json_t *value = profile_scalar(p);
    p->text_scalar = previous_text_scalar;
    bool is_string = json_is_string(value);
    json_decref(value);
    return is_string;
}

static json_t *profile_node(struct profile_yaml *p, size_t depth, enum profile_scope scope);

static int profile_store(json_t *map, const char *field, size_t len,
                         json_t *value, enum profile_scope child) {
    if (!value) return -1;
    int status;
    switch (child) {
    case PROFILE_TRANSCRIBE_PROVIDERS: {
        // Lift just the selected route into the envelope, without its name.
        json_t *entry = json_object_get(value, "entry");
        status = entry ? json_object_set(map, "entry", entry) : 0;
        break;
    }
    case PROFILE_TRANSCRIBE_ENTRY:
        status = json_object_set(map, "entry", value);
        break;
    case PROFILE_TRANSCRIBE_HEADERS:
        status = json_is_true(value) ? json_object_set_new(map, "headers_present", json_true()) : 0;
        break;
    case PROFILE_TRANSCRIBE_SECTION:
    case PROFILE_TRANSCRIBE_STRING:
        status = json_is_null(value) ? 0 : json_object_setn(map, field, len, value);
        break;
    default:
        return json_object_setn_new(map, field, len, value);
    }
    json_decref(value);
    return status;
}

static json_t *profile_map(struct profile_yaml *p, size_t depth, enum profile_scope scope) {
    json_t *map = json_object();
    const bool project = scope != PROFILE_FULL;
    json_t *seen = project ? json_object() : NULL;
    const bool strict = p->embed_config || p->transcribe_config;
    if (!map || (project && !seen)) goto fail;
    while (profile_next(p)) {
        if (p->event.type == YAML_MAPPING_END_EVENT) {
            if (scope == PROFILE_TRANSCRIBE_HEADERS) {
                json_decref(map);
                map = json_boolean(json_object_size(seen) != 0);
            }
            json_decref(seen);
            return map;
        }
        if (p->event.type != YAML_SCALAR_EVENT || !profile_implicit(&p->event)) goto fail;
        char *key = (char *)p->event.data.scalar.value;
        size_t len = p->event.data.scalar.length;
        if (!len || !profile_text_safe(key, len) ||
            memchr(key, '\r', len) || memchr(key, '\n', len) || memchr(key, '\t', len) ||
            (strict && !profile_strict_key(p, key))) goto fail;
        // Configuration field names are folded as in Viper; folder identities
        // under preferences remain exact. Manifests use yaml.v3 field names.
        for (size_t i = 0; p->config && p->identity_depth != depth && i < len; ++i) {
            // This projection supports ASCII keys only. Do not skip a key
            // that Go's Unicode lowercasing or EqualFold could recognize.
            if (strict && (unsigned char)key[i] >= 0x80) goto fail;
            if (key[i] >= 'A' && key[i] <= 'Z') key[i] += 'a' - 'A';
        }
        if (scope == PROFILE_EMBED_HEADERS || scope == PROFILE_TRANSCRIBE_HEADERS) {
            while (len && *key == ' ') { ++key; --len; }
            while (len && key[len - 1] == ' ') --len;
            if (!len) goto fail;
            key[len] = '\0';
        }
        if (!strcmp(key, "<<") || json_object_getn(project ? seen : map, key, len)) goto fail;
        enum profile_scope child;
        const bool keep = profile_select(p, scope, key, &child);
        if (project && json_object_setn_new(seen, key, len, json_true())) goto fail;
        // The key must survive the next event. Resolve only values; JSON
        // object keys stay text even when written in numeric/boolean form.
        json_t *name = keep ? json_stringn(key, len) : NULL;
        if (keep && !name) goto fail;
        if (!profile_next(p)) {
            json_decref(name);
            goto fail;
        }
        if (!keep) {
            if (strict) {
                // Check keys and implicit nodes even in discarded subtrees;
                // do not resolve aliases or copy their scalar values.
                json_t *discarded = profile_node(p, depth + 1, child);
                if (!discarded) goto fail;
                json_decref(discarded);
            } else if (!profile_skip(p, depth + 1)) goto fail;
            continue;
        }
        const char *field = json_string_value(name);
        // yaml.v3 decodes typed string fields using the scalar's spelling,
        // e.g. name: 010 must not turn into the octal value 8.
        p->text_scalar = child == PROFILE_EMBED_STRING || child == PROFILE_TRANSCRIBE_STRING ||
            (!p->config && depth == 0 && p->event.type == YAML_SCALAR_EVENT &&
             (!strcmp(field, "name") || !strcmp(field, "description") || !strcmp(field, "provider") ||
              !strcmp(field, "model") || !strcmp(field, "default_prompt") || !strcmp(field, "gist_id") ||
              !strcmp(field, "skills") || !strcmp(field, "agents_md") || !strcmp(field, "license") ||
              !strcmp(field, "compatibility") || !strcmp(field, "argument-hint")));
        size_t previous_identity_depth = p->identity_depth;
        if (p->config && !p->transcribe_config && depth == 1 && !strcmp(field, "preferences")) {
            p->identity_depth = depth + 1;
        }
        json_t *value = profile_node(p, depth + 1, child);
        p->identity_depth = previous_identity_depth;
        p->text_scalar = false;
        int status = profile_store(map, field, len, value, child);
        if (!status && p->loop_config && scope == PROFILE_TRANSCRIBE_ENTRY &&
            child == PROFILE_TRANSCRIBE_STRING && !json_object_getn(map, field, len)) status = -1;
        json_decref(name);
        if (status) goto fail;
    }
fail:
    json_decref(map);
    json_decref(seen);
    return NULL;
}

static json_t *profile_node(struct profile_yaml *p, size_t depth, enum profile_scope scope) {
    if (depth > PROFILE_YAML_DEPTH || !profile_implicit(&p->event)) return NULL;
    if (scope == PROFILE_TRANSCRIBE_STRING) {
        return p->event.type == YAML_SCALAR_EVENT ? profile_scalar(p) : NULL;
    }
    if (p->event.type == YAML_MAPPING_START_EVENT) return profile_map(p, depth, scope);
    if (scope == PROFILE_TRANSCRIBE_HEADERS) {
        // Only an empty mapping is supported. Validate all other shapes
        // without retaining any header name or value in the projection.
        json_t *discarded = profile_node(p, depth, PROFILE_EMBED_DISCARD);
        if (!discarded) return NULL;
        json_decref(discarded);
        return json_true();
    }
    if (scope == PROFILE_TRANSCRIBE_SECTION) {
        return p->event.type == YAML_SCALAR_EVENT && profile_plain_null(&p->event) ? json_null() : NULL;
    }
    if (scope == PROFILE_EMBED_CHAT_PROVIDERS || scope == PROFILE_EMBED_CHAT_ENTRY ||
        scope == PROFILE_TRANSCRIBE_PROVIDERS || scope == PROFILE_TRANSCRIBE_ENTRY) return NULL;
    if (p->event.type == YAML_SCALAR_EVENT) {
        return scope == PROFILE_EMBED_DISCARD ? json_null() : profile_scalar(p);
    }
    if (scope == PROFILE_EMBED_DISCARD) {
        while (profile_next(p)) {
            if (p->event.type == YAML_SEQUENCE_END_EVENT) return json_null();
            json_t *discarded = profile_node(p, depth + 1, scope);
            if (!discarded) break;
            json_decref(discarded);
        }
        return NULL;
    }
    if (scope != PROFILE_FULL) return NULL;
    json_t *items = json_array();
    if (!items) return NULL;
    while (profile_next(p)) {
        if (p->event.type == YAML_SEQUENCE_END_EVENT) return items;
        json_t *value = profile_node(p, depth + 1, PROFILE_FULL);
        if (!value || json_array_append_new(items, value)) break;
    }
    json_decref(items);
    return NULL;
}

static json_t *profile_document(struct profile_yaml *p) {
    if (!profile_next(p) || p->event.type != YAML_STREAM_START_EVENT || !profile_next(p)) return NULL;
    if (p->config && p->event.type == YAML_STREAM_END_EVENT) return json_object();
    if (p->event.type != YAML_DOCUMENT_START_EVENT ||
        p->event.data.document_start.tag_directives.start != p->event.data.document_start.tag_directives.end ||
        !profile_next(p)) return NULL;

    json_t *map = NULL;
    if (p->event.type == YAML_MAPPING_START_EVENT) {
        enum profile_scope scope = p->share_config ? PROFILE_SHARE_ROOT :
            (p->transcribe_config ? PROFILE_TRANSCRIBE_ROOT :
             (p->embed_config ? PROFILE_EMBED_ROOT : (p->config ? PROFILE_CONFIG : PROFILE_FULL)));
        map = profile_node(p, 0, scope);
    } else if (p->config && p->event.type == YAML_SCALAR_EVENT && profile_implicit(&p->event) &&
             p->event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE && !p->event.data.scalar.length) {
        map = json_object(); // An empty config is already accepted by the legacy reader.
    }
    if (map && (!profile_next(p) || p->event.type != YAML_DOCUMENT_END_EVENT ||
                !profile_next(p) || p->event.type != YAML_STREAM_END_EVENT ||
                (p->proxy_present && json_object_set_new(map, "proxy_present", json_true())) ||
                (p->route_override_present && json_object_set_new(map, "route_override_present", json_true())))) {
        json_decref(map);
        map = NULL;
    }
    return map;
}

static bool profile_mode(const uint8_t *mode, size_t len, const char *word) {
    return mode && len == strlen(word) && !memcmp(mode, word, len);
}

static size_t profile_yaml_error(uint8_t *out, size_t cap, const char *reason) {
    out[0] = '-';
    const size_t n = strlen(reason);
    if (n >= cap) return 1;
    memcpy(out + 1, reason, n);
    return n + 1;
}

size_t term_profile_yaml(const uint8_t *mode, size_t mode_len, const uint8_t *input,
                         size_t input_len, uint8_t *out, size_t out_cap) {
    if (!out || !out_cap) return 0;
    if (out_cap > PROFILE_YAML_PACKET) out_cap = PROFILE_YAML_PACKET;
    struct profile_yaml p = {.identity_depth = SIZE_MAX};
    p.swarm_config = profile_mode(mode, mode_len, "swarm-config");
    p.embed_config = profile_mode(mode, mode_len, "embed-config");
    p.loop_config = profile_mode(mode, mode_len, "loop-config");
    p.transcribe_config = p.loop_config || profile_mode(mode, mode_len, "transcribe-config");
    if (p.loop_config) {
        p.transcribe_name = (const uint8_t *)"ollama";
        p.transcribe_name_len = sizeof("ollama") - 1;
    }
    static const char entry_prefix[] = "transcribe-entry:";
    const size_t prefix_len = sizeof(entry_prefix) - 1;
    if (mode && mode_len > prefix_len && !memcmp(mode, entry_prefix, prefix_len)) {
        p.transcribe_config = true;
        p.transcribe_name = mode + prefix_len;
        p.transcribe_name_len = mode_len - prefix_len;
    }
    p.share_config = profile_mode(mode, mode_len, "share-config");
    p.config = p.swarm_config || p.embed_config || p.transcribe_config || p.share_config || profile_mode(mode, mode_len, "config");
    if (!p.config && !profile_mode(mode, mode_len, "agent") && !profile_mode(mode, mode_len, "skill")) {
        return profile_yaml_error(out, out_cap, "unsupported profile YAML mode");
    }
    size_t limit = p.config ? 1024u * 1024u : PROFILE_YAML_INPUT;
    if (input_len > limit) return profile_yaml_error(out, out_cap, "profile YAML exceeds input limit");
    if (input_len && (!input || memchr(input, 0, input_len))) {
        return profile_yaml_error(out, out_cap, "profile YAML must be valid UTF-8 without NUL bytes");
    }
    if (!yaml_parser_initialize(&p.parser)) return profile_yaml_error(out, out_cap, "cannot initialize YAML parser");
    yaml_parser_set_encoding(&p.parser, YAML_UTF8_ENCODING);
    yaml_parser_set_input_string(&p.parser, input_len ? input : (const uint8_t *)"", input_len);
    json_t *map = profile_document(&p);
    profile_delete_event(&p.event);
    yaml_parser_delete(&p.parser);
    if (p.numeric) freelocale(p.numeric);
    if (!map) return profile_yaml_error(out, out_cap, "invalid or unsafe profile YAML (expected a single bounded mapping)");

    size_t size = json_dumpb(map, NULL, 0, JSON_COMPACT);
    if (!size || size >= out_cap || json_dumpb(map, (char *)out + 1, size, JSON_COMPACT) != size) {
        json_decref(map);
        return profile_yaml_error(out, out_cap, "profile YAML exceeds output limit");
    }
    json_decref(map);
    out[0] = '+';
    return size + 1;
}
