#include "internal/codemode/receipt.h"
#include <string.h>

static bool valid_code(const json_t *value) {
    if (!json_is_string(value)) return false;
    size_t len = json_string_length(value);
    const char *text = json_string_value(value);
    if (len > CM_MAX_CODE || memchr(text, '\0', len)) return false;
    json_t *checked = json_stringn(text, len);
    if (!checked) return false;
    json_decref(checked);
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
        json_t *code = json_object_get(args, "code");
        if (code && !json_is_null(code) && !valid_code(code))
            return "code must be a UTF-8 string without NUL of at most 65536 bytes";
        // Labels are display-only, and malformed values are ignored.
    } else if (!cm_id_valid(json_object_get(args, "cell_id"))) {
        return "cell_id is required";
    }

    if (!optional_integer(json_object_get(args, "max_wait"), 0, 600))
        return "max_wait must be an integer between 0 and 600";
    if (!optional_integer(json_object_get(args, "max_output_tokens"), 0, 100000))
        return "max_output_tokens must be an integer between 1 and 100000";
    return NULL;
}
