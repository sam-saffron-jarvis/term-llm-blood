#define _GNU_SOURCE
#include "internal/tools/local_tools.h"
#include <string.h>

#define TOOL_MAX_JSON_DEPTH 64

static bool has_nul(const json_t *value) {
    return json_is_string(value) &&
           memchr(json_string_value(value), '\0', json_string_length(value));
}

/* Scan even unconstrained values, and bound both operands of json_equal. */
static const char *check_tree(json_t *value, unsigned depth) {
    if (depth >= TOOL_MAX_JSON_DEPTH) return "JSON nesting is too deep";
    if (has_nul(value)) return "JSON strings cannot contain NUL";
    json_t *child;
    const char *error;
    if (json_is_object(value)) {
        for (void *it = json_object_iter(value); it; it = json_object_iter_next(value, it)) {
            if (memchr(json_object_iter_key(it), '\0', json_object_iter_key_len(it)))
                return "JSON keys cannot contain NUL";
            error = check_tree(json_object_iter_value(it), depth + 1);
            if (error) return error;
        }
    } else if (json_is_array(value)) {
        size_t i;
        json_array_foreach(value, i, child) {
            error = check_tree(child, depth + 1);
            if (error) return error;
        }
    }
    return NULL;
}

static bool matches_type(const char *type, json_t *value) {
    if (!strcmp(type, "object")) return json_is_object(value);
    if (!strcmp(type, "array")) return json_is_array(value);
    if (!strcmp(type, "string")) return json_is_string(value);
    if (!strcmp(type, "integer")) return json_is_integer(value);
    if (!strcmp(type, "number")) return json_is_number(value);
    if (!strcmp(type, "boolean")) return json_is_boolean(value);
    if (!strcmp(type, "null")) return json_is_null(value);
    return false;
}

static bool size_allowed(json_t *schema, size_t size, const char *min, const char *max) {
    json_t *low = json_object_get(schema, min), *high = json_object_get(schema, max);
    return (!low || (json_is_integer(low) && json_integer_value(low) >= 0 &&
                     size >= (uintmax_t)json_integer_value(low))) &&
           (!high || (json_is_integer(high) && json_integer_value(high) >= 0 &&
                      size <= (uintmax_t)json_integer_value(high)));
}

static bool number_less(json_t *lhs, json_t *rhs) {
    if (json_is_integer(lhs) && json_is_integer(rhs))
        return json_integer_value(lhs) < json_integer_value(rhs);
    return json_number_value(lhs) < json_number_value(rhs);
}

static const char *validate_value(json_t *schema, json_t *value);

static const char *validate_object(json_t *schema, json_t *value) {
    json_t *props = json_object_get(schema, "properties");
    json_t *extra = json_object_get(schema, "additionalProperties");
    json_t *required = json_object_get(schema, "required");
    if ((props && !json_is_object(props)) || (required && !json_is_array(required)) ||
        (extra && !json_is_boolean(extra) && !json_is_object(extra)))
        return "Invalid tool schema";

    json_t *entry;
    size_t i;
    json_array_foreach(required, i, entry) {
        if (!json_is_string(entry)) return "Invalid tool schema";
        if (!json_object_get(value, json_string_value(entry))) return "Missing required argument";
    }
    const char *key;
    json_t *child;
    json_object_foreach(value, key, child) {
        json_t *sub = json_object_get(props, key);
        if (sub) {
            if (json_is_null(child)) {
                bool needed = false;
                json_array_foreach(required, i, entry) {
                    if (!strcmp(key, json_string_value(entry))) {
                        needed = true;
                        break;
                    }
                }
                if (!needed) continue;
            }
        } else if (json_is_object(extra)) {
            sub = extra;
        } else if (json_is_true(extra)) {
            continue;
        } else {
            return "Unknown tool argument";
        }
        const char *error = validate_value(sub, child);
        if (error) return error;
    }
    return NULL;
}

static const char *validate_value(json_t *schema, json_t *value) {
    if (!json_is_object(schema)) return "Invalid tool schema";
    json_t *type = json_object_get(schema, "type");
    if (type && (!json_is_string(type) || !matches_type(json_string_value(type), value)))
        return "Tool argument has the wrong type";

    json_t *choices = json_object_get(schema, "enum");
    if (choices) {
        if (!json_is_array(choices)) return "Invalid tool schema";
        size_t i;
        json_t *choice;
        json_array_foreach(choices, i, choice) {
            if (json_equal(choice, value)) break;
        }
        if (i == json_array_size(choices)) return "Tool argument is not an allowed value";
    }

    if (json_is_object(value)) return validate_object(schema, value);
    if (json_is_array(value)) {
        if (!size_allowed(schema, json_array_size(value), "minItems", "maxItems"))
            return "Tool argument array length is out of range";
        json_t *items = json_object_get(schema, "items");
        if (items) {
            if (!json_is_object(items)) return "Invalid tool schema";
            size_t i;
            json_t *entry;
            json_array_foreach(value, i, entry) {
                const char *error = validate_value(items, entry);
                if (error) return error;
            }
        }
    } else if (json_is_string(value)) {
        const char *text = json_string_value(value);
        size_t chars = 0;
        for (const unsigned char *p = (const unsigned char *)text; *p; ++p)
            if ((*p & 0xc0) != 0x80) ++chars;
        if (!size_allowed(schema, chars, "minLength", "maxLength"))
            return "Tool argument string length is out of range";
        json_t *pattern = json_object_get(schema, "pattern");
        if (pattern) {
            /* The measured Go schema uses only this provider:model pattern. */
            if (!json_is_string(pattern) || strcmp(json_string_value(pattern), "^[^:\\s]+:\\S+$"))
                return "Unsupported tool schema pattern";
            size_t prefix = strcspn(text, ": \t\n\f\r");
            if (!prefix || text[prefix] != ':' || !text[prefix + 1] ||
                strpbrk(text + prefix + 1, " \t\n\f\r"))
                return "Tool argument must use provider:model format";
        }
    } else if (json_is_number(value)) {
        json_t *min = json_object_get(schema, "minimum");
        json_t *max = json_object_get(schema, "maximum");
        if ((min && (!json_is_number(min) || number_less(value, min))) ||
            (max && (!json_is_number(max) || number_less(max, value))))
            return "Tool argument number is out of range";
    }
    return NULL;
}

int tool_validate(json_t *schema, json_t *args, const char **err) {
    const char *error = !json_is_object(args) ? "Arguments must be a JSON object" :
                        !json_is_object(schema) ? "Invalid tool schema" :
                        check_tree(args, 0);
    if (!error) error = check_tree(schema, 0);
    if (!error) error = validate_value(schema, args);
    if (err) *err = error;
    return error ? -1 : 0;
}

/* Tool names are protocol identifiers, not free-form argument strings. */
int tool_validate_name(json_t *name, const char **err) {
    const char *text = json_string_value(name);
    size_t len = json_string_length(name);
    const char *error = !len ? "Invalid tool name" : NULL;
    for (size_t i = 0; !error && i < len; ++i) {
        unsigned char c = (unsigned char)text[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.'))
            error = "Invalid tool name";
    }
    if (err) *err = error;
    return error ? -1 : 0;
}
