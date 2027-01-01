#include "internal/agents/profile/tool_schema.h"
#include <stdbool.h>
#include <string.h>

#define PROFILE_SCHEMA_DEPTH 32u
#define PROFILE_SCHEMA_NODES 4096u
#define PROFILE_SCHEMA_STRING 65536u
#define INSTALLED_PROFILE_SHA_PATTERN "^[0-9a-f]{64}$"

static const char unsupported[] = "Unsupported or invalid profile tool schema";
static const char invalid_args[] = "Profile tool arguments must be a bounded JSON object without NUL";

static bool bounded(const json_t *v, unsigned depth, unsigned *nodes) {
    if (!v || depth > PROFILE_SCHEMA_DEPTH || ++*nodes > PROFILE_SCHEMA_NODES) return false;
    if (json_is_string(v)) {
        size_t n = json_string_length(v);
        return n <= PROFILE_SCHEMA_STRING && !memchr(json_string_value(v), 0, n);
    }
    if (json_is_array(v)) {
        for (size_t i = 0; i < json_array_size(v); ++i)
            if (!bounded(json_array_get(v, i), depth + 1, nodes)) return false;
    } else if (json_is_object(v)) {
        for (void *it = json_object_iter((json_t *)v); it;
             it = json_object_iter_next((json_t *)v, it)) {
            size_t n = json_object_iter_key_len(it);
            if (n > PROFILE_SCHEMA_STRING || memchr(json_object_iter_key(it), 0, n) ||
                !bounded(json_object_iter_value(it), depth + 1, nodes)) return false;
        }
    }
    return true;
}

static bool is_text(const json_t *v, const char *s) {
    const char *text = json_string_value(v);
    return text && !strcmp(text, s);
}

static bool matches(const char *type, const json_t *v) {
    if (!strcmp(type, "object")) return json_is_object(v);
    if (!strcmp(type, "array")) return json_is_array(v);
    if (!strcmp(type, "string")) return json_is_string(v);
    if (!strcmp(type, "integer")) return json_is_integer(v);
    if (!strcmp(type, "number")) return json_is_number(v);
    if (!strcmp(type, "boolean")) return json_is_boolean(v);
    return !strcmp(type, "null") && json_is_null(v);
}

static long double number(const json_t *v) {
    return json_is_integer(v) ? (long double)json_integer_value(v) : (long double)json_real_value(v);
}

static bool same_value(const json_t *a, const json_t *b) {
    return json_is_number(a) && json_is_number(b) ? number(a) == number(b) : json_equal(a, b);
}

static bool limits(const json_t *schema, const char *min, const char *max) {
    json_t *lo = json_object_get(schema, min), *hi = json_object_get(schema, max);
    return !lo || !hi || number(lo) <= number(hi);
}

static bool size_value(const json_t *v) {
    return json_is_integer(v) && json_integer_value(v) >= 0;
}

static bool check(const json_t *s) {
    if (!json_is_object(s)) return false;
    const char *type = json_string_value(json_object_get(s, "type"));
    if (!type) return false;
    bool obj = !strcmp(type, "object"), arr = !strcmp(type, "array"), str = !strcmp(type, "string");
    bool num = !strcmp(type, "integer") || !strcmp(type, "number");
    if (!obj && !arr && !str && !num && strcmp(type, "boolean") && strcmp(type, "null")) return false;
    const char *key;
    json_t *v;
    json_object_foreach((json_t *)s, key, v) {
        if (!strcmp(key, "type")) continue;
        if (!strcmp(key, "description") || !strcmp(key, "title")) {
            if (!json_is_string(v)) return false;
        } else if (!strcmp(key, "enum") && !obj && !arr) {
            size_t n = json_array_size(v);
            if (!n || n > 128) return false;
            for (size_t i = 0; i < n; ++i) {
                json_t *entry = json_array_get(v, i);
                if (!matches(type, entry)) return false;
                for (size_t j = 0; j < i; ++j)
                    if (same_value(entry, json_array_get(v, j))) return false;
            }
        } else if (obj && !strcmp(key, "properties")) {
            if (!json_is_object(v)) return false;
            const char *property;
            json_t *entry;
            json_object_foreach(v, property, entry) {
                (void)property;
                if (!check(entry)) return false;
            }
        } else if (obj && !strcmp(key, "required")) {
            if (!json_is_array(v)) return false;
            json_t *properties = json_object_get(s, "properties");
            for (size_t i = 0; i < json_array_size(v); ++i) {
                const char *field = json_string_value(json_array_get(v, i));
                if (!field || !json_object_get(properties, field)) return false;
                for (size_t j = 0; j < i; ++j)
                    if (is_text(json_array_get(v, j), field)) return false;
            }
        } else if (obj && !strcmp(key, "additionalProperties")) {
            if (!json_is_boolean(v) && !check(v)) return false;
        } else if (arr && !strcmp(key, "items")) {
            if (!check(v)) return false;
        } else if ((str && (!strcmp(key, "minLength") || !strcmp(key, "maxLength"))) ||
                   (arr && (!strcmp(key, "minItems") || !strcmp(key, "maxItems"))) ||
                   (obj && (!strcmp(key, "minProperties") || !strcmp(key, "maxProperties")))) {
            if (!size_value(v)) return false;
        } else if (num && (!strcmp(key, "minimum") || !strcmp(key, "maximum"))) {
            if (!json_is_number(v)) return false;
        } else if (str && !strcmp(key, "pattern")) {
            // This exact full SHA pattern is implemented below. Never ignore a
            // regex or evaluate an arbitrary profile-supplied regex.
            if (!is_text(v, INSTALLED_PROFILE_SHA_PATTERN)) return false;
        } else return false;
    }
    if (obj) return limits(s, "minProperties", "maxProperties");
    if (arr) return limits(s, "minItems", "maxItems");
    if (str) return limits(s, "minLength", "maxLength");
    return !num || limits(s, "minimum", "maximum");
}

const char *profile_schema_check(const json_t *schema) {
    unsigned nodes = 0;
    return bounded(schema, 0, &nodes) && is_text(json_object_get(schema, "type"), "object") && check(schema)
        ? NULL : unsupported;
}

static bool size_ok(const json_t *s, size_t count, const char *min, const char *max) {
    json_t *lo = json_object_get(s, min), *hi = json_object_get(s, max);
    return (!lo || count >= (unsigned long long)json_integer_value(lo)) &&
           (!hi || count <= (unsigned long long)json_integer_value(hi));
}

static const char *validate(const json_t *s, const json_t *v) {
    if (!matches(json_string_value(json_object_get(s, "type")), v))
        return "Profile tool argument has the wrong type";
    json_t *choices = json_object_get(s, "enum");
    if (choices) {
        size_t i = 0, n = json_array_size(choices);
        while (i < n && !same_value(v, json_array_get(choices, i))) ++i;
        if (i == n) return "Profile tool argument is not in its enum";
    }
    if (json_is_object(v)) {
        if (!size_ok(s, json_object_size(v), "minProperties", "maxProperties"))
            return "Profile tool argument object size is out of range";
        json_t *required = json_object_get(s, "required");
        for (size_t i = 0; i < json_array_size(required); ++i) {
            if (!json_object_get(v, json_string_value(json_array_get(required, i))))
                return "Missing required profile tool argument";
        }
        json_t *properties = json_object_get(s, "properties"), *extra = json_object_get(s, "additionalProperties");
        const char *key;
        json_t *child;
        json_object_foreach((json_t *)v, key, child) {
            const json_t *sub = json_object_get(properties, key);
            if (!sub) {
                if (json_is_false(extra)) return "Unknown profile tool argument";
                if (!json_is_object(extra)) continue;
                sub = extra;
            }
            const char *error = validate(sub, child);
            if (error) return error;
        }
    } else if (json_is_array(v)) {
        size_t n = json_array_size(v);
        if (!size_ok(s, n, "minItems", "maxItems")) return "Profile tool argument array length is out of range";
        json_t *items = json_object_get(s, "items");
        if (items) for (size_t i = 0; i < n; ++i) {
            const char *error = validate(items, json_array_get(v, i));
            if (error) return error;
        }
    } else if (json_is_string(v)) {
        const unsigned char *text = (const unsigned char *)json_string_value(v);
        size_t chars = 0;
        for (const unsigned char *p = text; *p; ++p) if ((*p & 0xc0) != 0x80) ++chars;
        if (!size_ok(s, chars, "minLength", "maxLength")) return "Profile tool argument string length is out of range";
        if (json_object_get(s, "pattern") &&
            (json_string_length(v) != 64 || strspn((const char *)text, "0123456789abcdef") != 64))
            return "Profile tool argument must be 64 lowercase hexadecimal characters";
    } else if (json_is_number(v)) {
        json_t *min = json_object_get(s, "minimum"), *max = json_object_get(s, "maximum");
        if ((min && number(v) < number(min)) || (max && number(v) > number(max)))
            return "Profile tool argument number is out of range";
    }
    return NULL;
}

const char *profile_schema_validate(const json_t *schema, const json_t *args) {
    const char *error = profile_schema_check(schema);
    if (error) return error;
    unsigned nodes = 0;
    if (!json_is_object(args) || !bounded(args, 0, &nodes)) return invalid_args;
    return validate(schema, args);
}
