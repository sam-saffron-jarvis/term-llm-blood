#include "internal/app/proxy/legacyconfig/migration_providers.h"
#include "internal/app/proxy/legacyconfig/migration_presets.h"
#include "internal/app/proxy/legacyconfig/migrate.h"

#include <string.h>
#include <strings.h>

/* ClientProviderConfig is decoded into a typed Go struct in v8, not through
 * the standalone discovery JSON importer. Keep its case-sensitive canonical
 * vocabulary and its v8 omissions; never carry unknown fields forward. */
enum kind { STR, BOOL, INT, REAL, STRINGS, MAP, MODEL_LIST, OBJECT };
enum flags { POINTER = 1, ZERO_GUARD = 2 };
struct field {
    const char *name;
    enum kind kind;
    unsigned flags;
    const struct field *children;
};
#define F(name, kind) { #name, kind, 0, NULL }
#define P(name, kind) { #name, kind, POINTER, NULL }
#define O(name) { #name, OBJECT, POINTER, name }
#define GUARD { "stall_guard", OBJECT, POINTER | ZERO_GUARD, stall_guard }
#define END {NULL, 0, 0, NULL}
static const struct field stall_guard[] = {
    P(enabled, BOOL), P(shadow, BOOL), P(threshold, REAL), P(max_nudges, INT), END
};
static const struct field multi_agent[] = {F(enabled, BOOL), F(max_concurrent_subagents, INT), END};
static const struct field programmatic_tool_calling[] = {F(enabled, BOOL), F(tools, STRINGS), END};
static const struct field prompt_cache[] = {F(mode, STR), F(ttl, STR), END};
static const struct field responses[] = {
    F(reasoning_mode, STR), F(reasoning_context, STR), O(multi_agent), O(programmatic_tool_calling), O(prompt_cache), END
};
static const struct field file_upload[] = {
    F(native_mime_types, STRINGS), F(max_native_bytes, INT), F(text_embed_mime_types, STRINGS), F(max_text_embed_bytes, INT), END
};
static const struct field on_refusal[] = {F(cyber, STR), F(policy, STR), F(default, STR), END};
static const struct field model_fields[] = {
    F(id, STR), F(alias, STR), F(context_window, INT), F(max_output_tokens, INT),
    P(parse_reasoning, BOOL), P(include_reasoning, BOOL), F(thinking_param, STR), F(reasoning_efforts, STRINGS),
    F(default_reasoning_effort, STR), F(vision_via, STR), GUARD, O(on_refusal), END
};
static const struct field provider_fields[] = {
    F(type, STR), F(model, STR), F(fast_model, STR), F(fast_provider, STR), F(service_tier, STR),
    F(allowed_models, STRINGS), F(models, MODEL_LIST), F(reasoning, STR), P(thinking_summaries, BOOL),
    P(use_websocket, BOOL), P(use_previous_response_id, BOOL), P(request_encrypted_reasoning, BOOL),
    O(responses), O(file_upload), F(vision_via, STR), P(use_native_search, BOOL), F(context_window, INT),
    F(max_output_tokens, INT), P(no_stream_options, BOOL), F(vllm_thinking_param, STR), P(parse_reasoning, BOOL),
    P(include_reasoning, BOOL), F(thinking_param, STR), F(app_url, STR), F(app_title, STR), F(region, STR),
    F(model_map, MAP), P(think, BOOL), F(think_level, STR), P(top_k, INT), P(min_p, REAL),
    P(presence_penalty, REAL), P(num_ctx, INT), P(num_predict, INT), F(headers, MAP), GUARD, O(on_refusal), END
};
#undef END
#undef GUARD
#undef O
#undef P
#undef F

static const char *get_text(const json_t *v, const char *name) {
    const char *s = json_string_value(json_object_get(v, name));
    return s ? s : "";
}

/* Go strings.TrimSpace and unicode.IsSpace on already valid UTF-8. */
static size_t space_width(const unsigned char *p) {
    if (*p == ' ' || (*p >= '\t' && *p <= '\r'))
        return 1;
    if (*p == 0xc2 && (p[1] == 0x85 || p[1] == 0xa0))
        return 2;
    if (*p == 0xe1 && p[1] == 0x9a && p[2] == 0x80)
        return 3;
    if (*p == 0xe2 && ((p[1] == 0x80 && ((p[2] >= 0x80 && p[2] <= 0x8a) ||
        p[2] == 0xa8 || p[2] == 0xa9 || p[2] == 0xaf)) || (p[1] == 0x81 && p[2] == 0x9f)))
        return 3;
    return *p == 0xe3 && p[1] == 0x80 && p[2] == 0x80 ? 3 : 0;
}

static const char *trim(const char *s, size_t *len) {
    size_t n;
    while ((n = space_width((const unsigned char *)s)))
        s += n;
    const char *p = s, *end = s;
    while (*p) {
        n = space_width((const unsigned char *)p);
        if (n)
            p += n;
        else
            end = ++p;
    }
    *len = (size_t)(end - s);
    return s;
}

static int nonblank(const char *s) {
    size_t n;
    trim(s, &n);
    return n != 0;
}

static int norm_object(const json_t *, const struct field *, int, int, json_t **);

static int norm_model(const json_t *v, int wire, json_t **out) {
    if (json_is_string(v)) {
        size_t n;
        const char *s = trim(json_string_value(v), &n);
        if (wire && n) {
            *out = json_stringn(s, n);
            return *out ? SQLITE_OK : SQLITE_NOMEM;
        }
        *out = json_object();
        if (!*out || (n && json_object_set_new(*out, "id", json_stringn(s, n))))
            return SQLITE_NOMEM;
        return SQLITE_OK;
    }
    if (!json_is_object(v))
        return SQLITE_ERROR;
    int rc = norm_object(v, model_fields, wire, 1, out);
    if (rc != SQLITE_OK || !wire)
        return rc;
    if (nonblank(get_text(*out, "id")) && !nonblank(get_text(*out, "alias")) &&
        !nonblank(get_text(*out, "thinking_param")) && !nonblank(get_text(*out, "default_reasoning_effort")) &&
        !nonblank(get_text(*out, "vision_via")) && !json_object_get(*out, "context_window") &&
        !json_object_get(*out, "max_output_tokens") && !json_object_get(*out, "parse_reasoning") &&
        !json_object_get(*out, "include_reasoning") && !json_object_get(*out, "reasoning_efforts") &&
        !json_object_get(*out, "stall_guard") && !json_object_get(*out, "on_refusal")) {
        size_t n;
        const char *s = trim(get_text(*out, "id"), &n);
        json_t *simple = json_stringn(s, n);
        if (!simple)
            return SQLITE_NOMEM;
        json_decref(*out);
        *out = simple;
    }
    return SQLITE_OK;
}

static int norm_value(const json_t *v, const struct field *f, int wire, int strict, json_t **out) {
    *out = NULL;
    if (json_is_null(v))
        return SQLITE_OK;
    const char *key;
    json_t *entry;
    size_t i;
    switch (f->kind) {
    case STR:
        if (!json_is_string(v)) return SQLITE_ERROR;
        if (!json_string_length(v)) return SQLITE_OK;
        break;
    case BOOL:
        if (!json_is_boolean(v)) return SQLITE_ERROR;
        if (!(f->flags & POINTER) && json_is_false(v)) return SQLITE_OK;
        break;
    case INT:
        if (!json_is_integer(v)) return SQLITE_ERROR;
        if (!(f->flags & POINTER) && !json_integer_value(v)) return SQLITE_OK;
        break;
    case REAL:
        if (!json_is_number(v)) return SQLITE_ERROR;
        *out = json_real(json_number_value(v));
        return *out ? SQLITE_OK : SQLITE_NOMEM;
    case OBJECT: {
        if (!json_is_object(v)) return SQLITE_ERROR;
        int rc = norm_object(v, f->children, wire, strict, out);
        /* Model decoding explicitly normalizes an empty guard to nil. At
         * provider scope omitzero hides it on the wire only: DeepEqual must
         * still distinguish it from nil when merging two nonzero hints. */
        if (rc == SQLITE_OK && (wire || strict) && (f->flags & ZERO_GUARD) && !json_object_size(*out)) {
            json_decref(*out);
            *out = NULL;
        }
        return rc;
    }
    case MAP:
        if (!json_is_object(v)) return SQLITE_ERROR;
        if (wire && !json_object_size(v)) return SQLITE_OK;
        *out = json_object();
        if (!*out) return SQLITE_NOMEM;
        json_object_foreach((json_t *)v, key, entry) {
            if (!json_is_null(entry) && !json_is_string(entry)) return SQLITE_ERROR;
            if (json_is_null(entry) ? json_object_set_new(*out, key, json_string("")) : json_object_set(*out, key, entry))
                return SQLITE_NOMEM;
        }
        return SQLITE_OK;
    case STRINGS: case MODEL_LIST:
        if (!json_is_array(v)) return SQLITE_ERROR;
        if (wire && !json_array_size(v)) return SQLITE_OK;
        *out = json_array();
        if (!*out) return SQLITE_NOMEM;
        json_array_foreach(v, i, entry) {
            if (f->kind == MODEL_LIST) {
                json_t *model = NULL;
                int rc = norm_model(entry, wire, &model);
                if (rc == SQLITE_OK && json_array_append(*out, model))
                    rc = SQLITE_NOMEM;
                json_decref(model);
                if (rc != SQLITE_OK) return rc;
            } else {
                if (!json_is_null(entry) && !json_is_string(entry)) return SQLITE_ERROR;
                if (json_is_null(entry) ? json_array_append_new(*out, json_string("")) : json_array_append(*out, entry))
                    return SQLITE_NOMEM;
            }
        }
        return SQLITE_OK;
    }
    *out = json_incref((json_t *)v);
    return SQLITE_OK;
}

static int norm_object(const json_t *raw, const struct field *schema, int wire, int strict, json_t **out) {
    *out = json_object();
    if (!*out)
        return SQLITE_NOMEM;
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)raw, key, value) {
        const struct field *f = schema;
        for (; f->name && strcmp(f->name, key); ++f) {
            if (migration_equal_fold(key, f->name))
                return SQLITE_ERROR;
        }
        if (!f->name) {
            if (strict)
                return SQLITE_ERROR;
            continue;
        }
        json_t *v = NULL;
        int rc = norm_value(value, f, wire, strict, &v);
        if (rc == SQLITE_OK && v && json_object_set(*out, key, v))
            rc = SQLITE_NOMEM;
        json_decref(v);
        if (rc != SQLITE_OK)
            return rc;
    }
    return SQLITE_OK;
}

int proxy_migration_hint(const json_t *raw, json_t **comparison, json_t **wire) {
    *comparison = NULL;
    *wire = NULL;
    if (json_is_null(raw))
        return SQLITE_OK;
    if (!json_is_object(raw))
        return SQLITE_ERROR;
    int rc = norm_object(raw, provider_fields, 1, 0, wire);
    if (rc != SQLITE_OK || !json_object_size(*wire))
        return rc;  /* Caller ignores Go's zero-valued hint. */
    return norm_object(raw, provider_fields, 0, 0, comparison);
}

static int folded_word(const char *s, const char *word) {
    size_t n;
    s = trim(s, &n);
    return n == strlen(word) && !strncasecmp(s, word, n);
}

static int guard_ok(const json_t *guard) {
    const json_t *threshold = json_object_get(guard, "threshold");
    const json_t *nudges = json_object_get(guard, "max_nudges");
    return (!threshold || (json_number_value(threshold) >= 0 && json_number_value(threshold) <= 1)) &&
           (!nudges || (json_integer_value(nudges) >= 1 && json_integer_value(nudges) <= 3));
}

static int model_ok(const json_t *model) {
    if (json_is_string(model))
        return nonblank(json_string_value(model));
    if ((!nonblank(get_text(model, "id")) && !nonblank(get_text(model, "alias"))) ||
        json_integer_value(json_object_get(model, "context_window")) < 0 ||
        json_integer_value(json_object_get(model, "max_output_tokens")) < 0 ||
        !guard_ok(json_object_get(model, "stall_guard")))
        return 0;
    const json_t *efforts = json_object_get(model, "reasoning_efforts");
    if (json_array_size(efforts) > 32)
        return 0;
    size_t len;
    const char *def = trim(get_text(model, "default_reasoning_effort"), &len);
    if (!len)
        return 1;
    size_t i;
    json_t *entry;
    json_array_foreach(efforts, i, entry) {
        size_t n;
        const char *effort = trim(json_string_value(entry), &n);
        if (n == len && !strncasecmp(effort, def, n))
            return 1;
    }
    return 0;
}

static int header_name_ok(const char *name) {
    if (!*name || !strncasecmp(name, "x-term-llm-proxy-", sizeof("x-term-llm-proxy-") - 1))
        return 0;
    static const char *const forbidden[] = {
        "authorization", "x-api-key", "api-key", "x-goog-api-key", "host", "connection", "proxy-connection",
        "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
        "upgrade", "content-length", "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
        "x-real-ip", "x-original-url", "x-rewrite-url", "cookie"
    };
    for (size_t i = 0; i < sizeof(forbidden) / sizeof(forbidden[0]); ++i)
        if (!strcasecmp(name, forbidden[i]))
            return 0;
    for (const unsigned char *p = (const unsigned char *)name; *p; ++p) {
        if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
              (*p >= '0' && *p <= '9') || strchr("!#$%&'*+-.^_`|~", *p)))
            return 0;
    }
    return 1;
}

static int headers_ok(const json_t *headers) {
    if (json_object_size(headers) > 32)
        return 0;
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)headers, key, value) {
        const char *s = json_string_value(value);
        if (!header_name_ok(key) || !s || strlen(s) > 16384 || strstr(s, "$(") || strstr(s, "${"))
            return 0;
        for (const unsigned char *p = (const unsigned char *)s; *p; ++p)
            if ((*p < 32 && *p != '\t') || *p == 127)
                return 0;
        const char *other;
        json_t *ignored;
        json_object_foreach((json_t *)headers, other, ignored) {
            if (strcmp(key, other) && !strcasecmp(key, other))
                return 0;
        }
    }
    return 1;
}

int proxy_migration_validate_hint(const json_t *wire) {
    if (!json_is_object(wire))
        return SQLITE_ERROR;
    const char *type = get_text(wire, "type");
    if ((*type && !proxy_migration_profile_client_type(type)) ||
        !guard_ok(json_object_get(wire, "stall_guard")) || !headers_ok(json_object_get(wire, "headers")))
        return SQLITE_ERROR;
    const char *reasoning = get_text(wire, "reasoning");
    if (nonblank(reasoning) && !folded_word(reasoning, "auto") && !folded_word(reasoning, "enabled") &&
        !folded_word(reasoning, "disabled"))
        return SQLITE_ERROR;
    const json_t *allow = json_object_get(wire, "allowed_models"), *models = json_object_get(wire, "models");
    const json_t *map = json_object_get(wire, "model_map"), *upload = json_object_get(wire, "file_upload");
    const json_t *multi = json_object_get(json_object_get(wire, "responses"), "multi_agent");
    if (json_array_size(allow) > 256 || json_array_size(models) > 256 || json_object_size(map) > 256 ||
        json_array_size(json_object_get(upload, "native_mime_types")) > 64 ||
        json_array_size(json_object_get(upload, "text_embed_mime_types")) > 64 ||
        json_integer_value(json_object_get(upload, "max_native_bytes")) < 0 ||
        json_integer_value(json_object_get(upload, "max_text_embed_bytes")) < 0 ||
        json_integer_value(json_object_get(multi, "max_concurrent_subagents")) < 0)
        return SQLITE_ERROR;
    static const char *const nonnegative[] = { "context_window", "max_output_tokens", "top_k", "num_ctx" };
    for (size_t i = 0; i < sizeof(nonnegative) / sizeof(nonnegative[0]); ++i)
        if (json_integer_value(json_object_get(wire, nonnegative[i])) < 0)
            return SQLITE_ERROR;
    double min_p = json_number_value(json_object_get(wire, "min_p"));
    if (min_p < 0 || min_p > 1 || json_integer_value(json_object_get(wire, "num_predict")) < -1)
        return SQLITE_ERROR;
    const char *key;
    json_t *entry;
    json_object_foreach((json_t *)map, key, entry) {
        const char *value = json_string_value(entry);
        if (!nonblank(key) || !value || !nonblank(value))
            return SQLITE_ERROR;
    }
    size_t i;
    json_array_foreach(allow, i, entry) {
        const unsigned char *s = (const unsigned char *)json_string_value(entry);
        if (!s || !*s)
            return SQLITE_ERROR;
        for (; *s; ++s)
            if (*s == '*' || *s == '?' || space_width(s))
                return SQLITE_ERROR;
    }
    json_array_foreach(models, i, entry)
        if (!model_ok(entry))
            return SQLITE_ERROR;
    return SQLITE_OK;
}

int proxy_client_config_normalize(const json_t *raw, json_t **out) {
    return norm_object(raw, provider_fields, 1, 1, out);
}
