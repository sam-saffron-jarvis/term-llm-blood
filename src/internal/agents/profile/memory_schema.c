#include "internal/agents/profile/memory_schema.h"

#include <string.h>

static const char *memory_string(const json_t *value) {
    const char *text = json_string_value(value);
    return text && strlen(text) == json_string_length(value) ? text : NULL;
}

static bool memory_equals(const json_t *value, const char *expected) {
    const char *text = memory_string(value);
    return text && !strcmp(text, expected);
}

static bool memory_string_property(const json_t *value) {
    return memory_equals(json_object_get(value, "type"), "string");
}

bool profile_memory_declaration(const char *key, const char *script,
                            const json_t *env, const json_t *schema) {
    if (!key || !*key || !script || strcmp(script, "scripts/memory_write.py") ||
        !json_is_object(env) || json_object_size(env) != 1 ||
        !memory_equals(json_object_get(env, "MEMORY_AGENT"), key) ||
        !memory_equals(json_object_get(schema, "type"), "object") ||
        !json_is_false(json_object_get(schema, "additionalProperties"))) return false;

    const json_t *properties = json_object_get(schema, "properties");
    const json_t *expected_sha = json_object_get(properties, "expected_sha");
    const json_t *expected_sha256 = json_object_get(properties, "expected_sha256");
    if ((expected_sha && expected_sha256) ||
        !memory_string_property(expected_sha ? expected_sha : expected_sha256) ||
        !memory_string_property(json_object_get(properties, "path"))) return false;

    const json_t *required = json_object_get(schema, "required");
    size_t i;
    json_t *value;
    json_array_foreach(required, i, value) {
        if (memory_equals(value, "path")) return true;
    }
    return false;
}

/* Same lexical fragment scope as legacy memory_inspect. It is not a
 * filesystem check: the trusted compare-and-replace script owns storage. */
static bool memory_fragment(const char *path) {
    if (!path || strncmp(path, "fragments/", 10) || strlen(path) > 240 || strstr(path, ".."))
        return false;
    const char *p = path + 10, *end = p + strlen(p);
    if (end - p <= 3 || strcmp(end - 3, ".md")) return false;
    bool category = true, first = true;
    for (; p < end - 3; p++) {
        char c = *p;
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
            first = false;
            continue;
        }
        if (first) return false;
        if (c == '/') {
            category = false;
            first = true;
            continue;
        }
        if (c != '-' && c != '_' && (c != '.' || category)) return false;
    }
    return !category && !first;
}

static bool memory_sha256(const json_t *value) {
    const char *text = memory_string(value);
    if (!text || json_string_length(value) != 64) return false;
    for (; *text; text++) {
        if (!(*text >= '0' && *text <= '9') && !(*text >= 'a' && *text <= 'f')) return false;
    }
    return true;
}

bool profile_memory_validate(const json_t *args) {
    if (!memory_fragment(memory_string(json_object_get(args, "path")))) return false;
    const json_t *action = json_object_get(args, "action");
    const json_t *op = json_object_get(args, "op");
    const json_t *operation = json_object_get(args, "operation");
    if ((action != NULL) + (op != NULL) + (operation != NULL) > 1) return false;
    if (!action) action = op ? op : operation;

    const json_t *sha = json_object_get(args, "expected_sha");
    const json_t *sha256 = json_object_get(args, "expected_sha256");
    if (sha && sha256) return false;
    if (!sha) sha = sha256;

    // A no-hash call must be explicitly create-only. A declaration whose
    // script only supports updates need not include an operation selector.
    if (memory_equals(action, "create")) return !sha;
    return (!action || memory_equals(action, "update")) && memory_sha256(sha);
}
