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
    // Provider-safe MCP names can contain uppercase letters, digits, underscores
    // and hyphens. The native roster and parent dispatcher still check exact
    // membership before executing a callback.
    if (!name || len == 0 || len > CM_RPC_MAX_NAME) return false;
    for (size_t i = 0; i < len; i++) {
        char ch = name[i];
        if ((ch < 'a' || ch > 'z') && (ch < 'A' || ch > 'Z') &&
            (ch < '0' || ch > '9') && ch != '_' && ch != '-') return false;
    }
    static const char *const reserved[] = {
        "__proto__", "constructor", "prototype", "then",
        "code_mode", "spawn_script", "wait_script", "cancel_script",
        "swarm_run",
        "board_read", "board_post",
    };
    for (size_t i = 0; i < sizeof(reserved) / sizeof(*reserved); i++) {
        if (name_is(name, len, reserved[i])) return false;
    }
    return true;
}

bool cm_rpc_swarm_op(const char *name, size_t len) {
    return name && (name_is(name, len, CM_RPC_SWARM) || name_is(name, len, "swarm.list") ||
                    name_is(name, len, "swarm.read") || name_is(name, len, "swarm.post"));
}

bool cm_rpc_request_name(const char *name, size_t len) {
    return cm_rpc_swarm_op(name, len) || cm_rpc_name(name, len);
}

static json_t *request_packet(const char *wire, size_t len, uint32_t expected, bool bridged) {
    if (!wire || len < 2 || len > CM_MAX_REQUEST || wire[0] != 'Q' ||
        expected == 0 || expected > (bridged ? CM_MAX_BRIDGE_CALLS : CM_MAX_CALLS) ||
        !bounded_packet(wire + 1, len - 1, CM_MAX_REQUEST_DEPTH))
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

static bool optional_string(json_t *object, const char *name) {
    json_t *field = json_object_get(object, name);
    return !field || json_is_string(field);
}

static bool optional_object(json_t *object, const char *name) {
    json_t *field = json_object_get(object, name);
    return !field || json_is_object(field);
}

static bool mcp_fields(json_t *object, const char *const *allowed, size_t length) {
    if (!json_is_object(object)) return false;
    const char *key;
    json_t *value;
    json_object_foreach(object, key, value) {
        (void)value;
        bool found = false;
        for (size_t i = 0; i < length; i++) if (!strcmp(key, allowed[i])) found = true;
        if (!found) return false;
    }
    return true;
}

static bool content_ok(json_t *content, bool host, bool *has_image) {
    if (!json_is_array(content)) return false;
    size_t i;
    json_t *block;
    json_array_foreach(content, i, block) {
        const char *type = json_string_value(json_object_get(block, "type"));
        if (!type || !optional_object(block, "_meta") || !optional_object(block, "annotations")) return false;
        if (!strcmp(type, "text")) {
            const char *const keys[] = {"type", "text", "_meta", "annotations"};
            if (!mcp_fields(block, keys, sizeof keys / sizeof *keys) ||
                !json_is_string(json_object_get(block, "text"))) return false;
        } else if (!strcmp(type, "image")) {
            const char *const raw[] = {"type", "data", "mimeType", "_meta", "annotations"};
            const char *const projected[] = {"type", "handle", "mimeType", "_meta", "annotations"};
            if (!mcp_fields(block, host ? raw : projected, sizeof raw / sizeof *raw) ||
                !json_is_string(json_object_get(block, host ? "data" : "handle")) ||
                !json_is_string(json_object_get(block, "mimeType"))) return false;
            *has_image = true;
        } else if (!strcmp(type, "resource_link")) {
            const char *const keys[] = {"type", "uri", "name", "title", "description", "mimeType", "size", "_meta", "annotations"};
            json_t *size = json_object_get(block, "size");
            if (!mcp_fields(block, keys, sizeof keys / sizeof *keys) ||
                !json_is_string(json_object_get(block, "uri")) || !json_is_string(json_object_get(block, "name")) ||
                !optional_string(block, "title") || !optional_string(block, "description") ||
                !optional_string(block, "mimeType") || (size && !json_is_integer(size))) return false;
        } else if (!strcmp(type, "resource")) {
            const char *const keys[] = {"type", "resource", "_meta", "annotations"};
            const char *const resource_keys[] = {"uri", "mimeType", "text", "_meta"};
            json_t *resource = json_object_get(block, "resource");
            if (!mcp_fields(block, keys, sizeof keys / sizeof *keys) ||
                !mcp_fields(resource, resource_keys, sizeof resource_keys / sizeof *resource_keys) ||
                !json_is_string(json_object_get(resource, "uri")) || !json_is_string(json_object_get(resource, "text")) ||
                !optional_string(resource, "mimeType") || !optional_object(resource, "_meta")) return false;
        } else {
            // Unknown discriminators fail closed.
            return false;
        }
    }
    return true;
}

static json_t *rpc_reply(const char *wire, size_t len, bool typed, bool host) {
    const size_t limit = host && !typed ? CM_MAX_HOST_REPLY : CM_MAX_REPLY;
    if (!wire || !len || len > limit || !bounded_packet(wire, len, CM_PACKET_DEPTH))
        return NULL;
    json_t *packet = json_loadb(wire, len, JSON_REJECT_DUPLICATES, NULL);
    if (json_is_object(packet)) {
        size_t fields = json_object_size(packet);
        json_t *content = json_object_get(packet, "content");
        if (!typed && json_is_array(content) && !json_object_get(packet, "text")) {
            json_t *structured = json_object_get(packet, "structuredContent");
            json_t *failed = json_object_get(packet, "isError");
            if (fields != 1u + (structured != NULL) + (failed != NULL) ||
                (failed && !json_is_boolean(failed))) goto invalid;
            bool has_image = false;
            if (!content_ok(content, host, &has_image) || (!has_image && len > CM_MAX_REPLY)) goto invalid;
            return packet;
        }
        if (fields == 1) {
            size_t error_len = json_string_length(json_object_get(packet, "error"));
            if ((error_len > 0 && error_len <= 4089) ||
                (typed && (json_is_object(json_object_get(packet, "value")) || json_is_array(json_object_get(packet, "value")))))
                return packet;
        } else if (!typed && (fields == 3 || (!host && fields == 4 && content))) {
            bool has_image = false;
            json_t *text = json_object_get(packet, "text");
            if (json_is_string(text) && json_string_length(text) <= CM_MAX_REPLY_TEXT &&
                json_is_boolean(json_object_get(packet, "isError")) &&
                json_is_boolean(json_object_get(packet, "timedOut")) &&
                (!content || (content_ok(content, false, &has_image) && has_image)))
                return packet;
        }
    }
invalid:
    json_decref(packet);
    return NULL;
}

json_t *cm_rpc_reply(const char *wire, size_t len, bool typed) {
    return rpc_reply(wire, len, typed, false);
}

json_t *cm_rpc_host_reply(const char *wire, size_t len, bool typed) {
    return rpc_reply(wire, len, typed, true);
}
