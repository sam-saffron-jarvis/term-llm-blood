#include "code.h"

#include <string.h>

#define CM_PACKET_DEPTH 64

// Bound nesting before Jansson allocates a tree. Jansson checks JSON syntax
// and UTF-8; this scan only distinguishes string contents from delimiters.
static bool bounded_packet(const char *bytes, size_t length, unsigned max_depth) {
    unsigned depth = 0;
    bool quoted = false;
    bool escaped = false;
    for (size_t i = 0; i < length; i++) {
        char ch = bytes[i];
        if (ch == '\0') return false;
        if (quoted) {
            if (escaped) escaped = false;
            else if (ch == '\\') escaped = true;
            else if (ch == '"') quoted = false;
        } else if (ch == '"') {
            quoted = true;
        } else if (ch == '{' || ch == '[') {
            if (++depth > max_depth) return false;
        } else if (ch == '}' || ch == ']') {
            if (depth == 0) return false;
            depth--;
        }
    }
    return !quoted && depth == 0;
}

static bool valid_write_keys(json_t *writes) {
    const char *key;
    json_t *value;
    json_object_foreach(writes, key, value) {
        if (!*key || strcmp(key, "__proto__") == 0 ||
            strcmp(key, "constructor") == 0 || strcmp(key, "prototype") == 0)
            return false;
    }
    return true;
}

static int count_write_bytes(const char *bytes, size_t size, void *data) {
    (void)bytes;
    size_t *remaining = data;
    if (size > *remaining) return -1;
    *remaining -= size;
    return 0;
}

json_t *cm_packet(const char *bytes, size_t length) {
    if (!bytes || length == 0 || length > CM_MAX_PACKET ||
        !bounded_packet(bytes, length, CM_PACKET_DEPTH))
        return NULL;

    // Do not enable JSON_ALLOW_NUL or JSON_DISABLE_EOF_CHECK.
    json_t *packet = json_loadb(bytes, length, JSON_REJECT_DUPLICATES, NULL);
    if (!packet) return NULL;
    if (!json_is_object(packet) || json_object_size(packet) != 4) goto invalid;

    json_t *ok = json_object_get(packet, "ok");
    json_t *output = json_object_get(packet, "output");
    json_t *writes = json_object_get(packet, "writes");
    json_t *error = json_object_get(packet, "error");
    if (!json_is_boolean(ok) || !json_is_string(output) ||
        !json_is_object(writes) || !json_is_string(error) ||
        json_string_length(output) > CM_MAX_OUT ||
        json_string_length(error) > CM_MAX_OUT ||
        (json_is_false(ok) && json_object_size(writes) != 0) ||
        !valid_write_keys(writes))
        goto invalid;

    size_t remaining = CM_MAX_STATE;
    if (json_dump_callback(writes, count_write_bytes, &remaining, JSON_COMPACT) != 0)
        goto invalid;
    return packet;

invalid:
    json_decref(packet);
    return NULL;
}

static bool valid_request_name(const json_t *value) {
    if (!json_is_string(value)) return false;
    const char *name = json_string_value(value);
    size_t len = json_string_length(value);
    if (len == 0 || name[0] < 'a' || name[0] > 'z') return false;
    for (size_t i = 1; i < len; i++) {
        char ch = name[i];
        if ((ch < 'a' || ch > 'z') && (ch < '0' || ch > '9') && ch != '_')
            return false;
    }
    return true;
}

json_t *cm_request(const char *wire, size_t len, uint32_t expected) {
    if (!wire || len < 2 || len > CM_MAX_REQUEST || wire[0] != 'Q' ||
        expected == 0 || !bounded_packet(wire + 1, len - 1, CM_MAX_REQUEST_DEPTH))
        return NULL;

    // Jansson also rejects decoded NUL and trailing data with these flags.
    json_t *packet = json_loadb(wire + 1, len - 1, JSON_REJECT_DUPLICATES, NULL);
    if (!packet) return NULL;
    if (json_is_object(packet) && json_object_size(packet) == 3) {
        json_t *id = json_object_get(packet, "id");
        if (json_is_integer(id) && json_integer_value(id) == (json_int_t)expected &&
            valid_request_name(json_object_get(packet, "name")) &&
            json_is_object(json_object_get(packet, "arguments")))
            return packet;
    }
    json_decref(packet);
    return NULL;
}
