#include "internal/codemode/bridge_rpc.h"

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

static bool identifier(const char *name, size_t len) {
    if (!name || len == 0 || name[0] < 'a' || name[0] > 'z') return false;
    for (size_t i = 1; i < len; i++) {
        char ch = name[i];
        if ((ch < 'a' || ch > 'z') && (ch < '0' || ch > '9') && ch != '_')
            return false;
    }
    return true;
}

static bool name_is(const char *name, size_t len, const char *literal) {
    return len == strlen(literal) && memcmp(name, literal, len) == 0;
}

bool cm_rpc_name(const char *name, size_t len) {
    if (len > CM_RPC_MAX_NAME || !identifier(name, len)) return false;
    static const char *const reserved[] = {
        "constructor", "prototype", "then",
        "code_mode", "spawn_script", "wait_script", "cancel_script",
        "swarm_run", "spawn_agent", "wait_agent", "cancel_agent",
        "continue_agent", "queue_agent", "list_agents", "wait_for_jobs",
        "board_read", "board_post",
    };
    for (size_t i = 0; i < sizeof(reserved) / sizeof(*reserved); i++) {
        if (name_is(name, len, reserved[i])) return false;
    }
    return true;
}

bool cm_rpc_request_name(const char *name, size_t len) {
    return name && (name_is(name, len, CM_RPC_SWARM) || cm_rpc_name(name, len));
}

static json_t *request_packet(const char *wire, size_t len, uint32_t expected, bool bridged) {
    if (!wire || len < 2 || len > CM_MAX_REQUEST || wire[0] != 'Q' ||
        expected == 0 || !bounded_packet(wire + 1, len - 1, CM_MAX_REQUEST_DEPTH))
        return NULL;

    // Jansson also rejects decoded NUL and trailing data with these flags.
    json_t *packet = json_loadb(wire + 1, len - 1, JSON_REJECT_DUPLICATES, NULL);
    if (!packet) return NULL;
    if (json_is_object(packet) && json_object_size(packet) == 3) {
        json_t *id = json_object_get(packet, "id");
        json_t *name = json_object_get(packet, "name");
        const char *str = json_string_value(name);
        size_t size = json_string_length(name);
        if (json_is_integer(id) && json_integer_value(id) == (json_int_t)expected &&
            (bridged ? cm_rpc_request_name(str, size) : identifier(str, size)) &&
            json_is_object(json_object_get(packet, "arguments")))
            return packet;
    }
    json_decref(packet);
    return NULL;
}

json_t *cm_request(const char *wire, size_t len, uint32_t expected) {
    return request_packet(wire, len, expected, false);
}

json_t *cm_bridge_request(const char *wire, size_t len, uint32_t expected) {
    return request_packet(wire, len, expected, true);
}

json_t *cm_rpc_reply(const char *wire, size_t len, bool typed) {
    if (!wire || !len || len > CM_MAX_REPLY || !bounded_packet(wire, len, CM_PACKET_DEPTH))
        return NULL;
    json_t *packet = json_loadb(wire, len, JSON_REJECT_DUPLICATES, NULL);
    if (json_is_object(packet)) {
        size_t fields = json_object_size(packet);
        if (fields == 1) {
            size_t error_len = json_string_length(json_object_get(packet, "error"));
            if ((error_len > 0 && error_len <= 4089) ||
                (typed && json_is_object(json_object_get(packet, "value"))))
                return packet;
        } else if (!typed && fields == 3) {
            json_t *text = json_object_get(packet, "text");
            if (json_is_string(text) && json_string_length(text) <= CM_MAX_REPLY_TEXT &&
                json_is_boolean(json_object_get(packet, "isError")) &&
                json_is_boolean(json_object_get(packet, "timedOut")))
                return packet;
        }
    }
    json_decref(packet);
    return NULL;
}
