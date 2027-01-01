#include "internal/codemode/code.h"
#include <string.h>

#define CM_MAX_LABEL_CHARS 76

static bool valid_string(const json_t *value, size_t max_bytes, size_t max_chars) {
    if (!json_is_string(value)) return false;
    size_t len = json_string_length(value);
    const char *text = json_string_value(value);
    if (len > max_bytes || memchr(text, '\0', len)) return false;

    // Also check strings built with Jansson's unchecked constructors.
    json_t *checked = json_stringn(text, len);
    if (!checked) return false;
    json_decref(checked);

    if (max_chars) {
        size_t chars = 0;
        for (size_t i = 0; i < len; ++i) {
            if (((unsigned char)text[i] & 0xc0) != 0x80 && ++chars > max_chars)
                return false;
        }
    }
    return true;
}

static bool valid_id(const json_t *value) {
    if (!json_is_string(value)) return false;
    size_t len = json_string_length(value);
    const char *id = json_string_value(value);
    if (len < 2 || len > 20 || id[0] != 's') return false;
    for (size_t i = 1; i < len; ++i) {
        if (id[i] < '0' || id[i] > '9') return false;
    }
    return true;
}

static bool optional_integer(const json_t *value, json_int_t min, json_int_t max) {
    if (!value || json_is_null(value)) return true;
    if (!json_is_integer(value)) return false;
    json_int_t n = json_integer_value(value);
    return n >= min && n <= max;
}

static bool key_is(void *iter, const char *name) {
    size_t len = strlen(name);
    return json_object_iter_key_len(iter) == len &&
           memcmp(json_object_iter_key(iter), name, len) == 0;
}

const char *cm_validate(const char *name, json_t *args) {
    if (!name) return "Unknown code tool";
    bool spawn = strcmp(name, "spawn_script") == 0;
    bool wait = strcmp(name, "wait_script") == 0;
    if (!spawn && !wait && strcmp(name, "cancel_script") != 0)
        return "Unknown code tool";
    if (!json_is_object(args)) return "Arguments must be a JSON object";

    for (void *iter = json_object_iter(args); iter; iter = json_object_iter_next(args, iter)) {
        if (spawn && (key_is(iter, "code") || key_is(iter, "label"))) continue;
        if (!spawn && key_is(iter, "cell_id")) continue;
        if ((spawn || wait) && (key_is(iter, "max_wait") || key_is(iter, "max_output_tokens")))
            continue;
        return "Unknown code tool argument";
    }

    if (spawn) {
        if (!valid_string(json_object_get(args, "code"), CM_MAX_CODE, 0))
            return "code must be a UTF-8 string without NUL of at most 65536 bytes";
        const json_t *label = json_object_get(args, "label");
        if (label && !json_is_null(label) &&
            !valid_string(label, 4 * CM_MAX_LABEL_CHARS, CM_MAX_LABEL_CHARS))
            return "label must be a UTF-8 string without NUL of at most 76 characters";
    } else if (!valid_id(json_object_get(args, "cell_id"))) {
        return "cell_id must be s followed by 1 to 19 digits";
    }

    if (!optional_integer(json_object_get(args, "max_wait"), 0, 600))
        return "max_wait must be an integer between 0 and 600";
    if (!optional_integer(json_object_get(args, "max_output_tokens"), 1, 100000))
        return "max_output_tokens must be an integer between 1 and 100000";
    return NULL;
}
