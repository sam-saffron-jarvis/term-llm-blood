#include "internal/mcp/mcp.h"
#include <string.h>

#define MP_FUNCTION_NAME_MAX 64u
#define MP_CATALOG_TOOLS_MAX 128u
#define MP_DESCRIPTION_MAX 4096u
#define MP_SCHEMA_MAX (64u * 1024u)
#define MP_SCHEMA_DEPTH_MAX 64u

static bool ascii_alnum(unsigned char ch) {
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
           (ch >= '0' && ch <= '9');
}

static bool function_char(unsigned char ch) {
    return ascii_alnum(ch) || ch == '-' || ch == '_';
}

static size_t server_length(const char *server) {
    if (!server || !ascii_alnum((unsigned char)server[0])) return 0;
    size_t len = 0;
    for (; len < MP_FUNCTION_NAME_MAX - 2 && server[len]; ++len) {
        if (!function_char((unsigned char)server[len])) return 0;
        if (server[len] == '_' && len && server[len - 1] == '_') return 0;
    }
    // The first double underscore must be the separator, even if the tool
    // starts with an underscore. Never normalize, truncate, or hash names.
    if (server[len] || server[len - 1] == '_') return 0;
    if (len == sizeof("webmcp") - 1) {
        size_t i = 0;
        while (i < len && (server[i] | 0x20) == "webmcp"[i]) ++i;
        if (i == len) return 0;
    }
    return len;
}

static bool schema_depth_ok(json_t *value, unsigned depth, size_t *nodes) {
    if (!depth || !*nodes) return false;
    --*nodes;
    if (json_is_object(value)) {
        void *iter = json_object_iter(value);
        for (; iter; iter = json_object_iter_next(value, iter)) {
            if (!schema_depth_ok(json_object_iter_value(iter), depth - 1, nodes))
                return false;
        }
    } else if (json_is_array(value)) {
        size_t i;
        json_t *item;
        json_array_foreach(value, i, item) {
            if (!schema_depth_ok(item, depth - 1, nodes)) return false;
        }
    }
    return true;
}

static int count_bytes(const char *buffer, size_t size, void *data) {
    (void)buffer;
    size_t *remaining = data;
    if (size > *remaining) return -1;
    *remaining -= size;
    return 0;
}

json_t *mp_catalog(const char *server, json_t *tools, const char **err) {
    size_t prefix = server_length(server);
    const char *error = "Invalid MCP catalog server name";
    json_t *catalog = NULL, *seen = NULL;
    if (!prefix) goto fail;
    error = "Invalid MCP tools list";
    if (!json_is_array(tools) || json_array_size(tools) > MP_CATALOG_TOOLS_MAX)
        goto fail;
    error = "Could not allocate MCP catalog";
    catalog = json_array();
    seen = json_object();
    if (!catalog || !seen) goto fail;

    size_t i;
    json_t *tool;
    json_array_foreach(tools, i, tool) {
        json_t *original = json_object_get(tool, "name");
        const char *name = json_string_value(original);
        size_t len = json_string_length(original);
        error = "Invalid MCP tool name";
        if (!name || !len || len > MP_FUNCTION_NAME_MAX - prefix - 2) goto fail;
        for (size_t j = 0; j < len; ++j) {
            if (!function_char((unsigned char)name[j])) goto fail;
        }
        char qualified[MP_FUNCTION_NAME_MAX + 1];
        memcpy(qualified, server, prefix);
        memcpy(qualified + prefix, "__", 2);
        memcpy(qualified + prefix + 2, name, len);
        qualified[prefix + 2 + len] = '\0';
        error = "Duplicate MCP tool name";
        if (json_object_get(seen, qualified)) goto fail;

        json_t *schema = json_object_get(tool, "inputSchema");
        size_t nodes = MP_SCHEMA_MAX, bytes = MP_SCHEMA_MAX;
        error = "Invalid or oversized MCP input schema";
        if (!json_is_object(schema) || !schema_depth_ok(schema, MP_SCHEMA_DEPTH_MAX, &nodes) ||
            json_dump_callback(schema, count_bytes, &bytes, JSON_COMPACT) != 0)
            goto fail;

        json_t *output = json_object_get(tool, "outputSchema");
        nodes = bytes = MP_SCHEMA_MAX;
        error = "Invalid or oversized MCP output schema";
        if (output && !json_is_null(output) &&
            (!json_is_object(output) || !schema_depth_ok(output, MP_SCHEMA_DEPTH_MAX, &nodes) ||
             json_dump_callback(output, count_bytes, &bytes, JSON_COMPACT) != 0))
            goto fail;

        json_t *description = json_object_get(tool, "description");
        error = "Invalid or oversized MCP tool description";
        if (description && (!json_is_string(description) ||
                            json_string_length(description) > MP_DESCRIPTION_MAX ||
                            memchr(json_string_value(description), '\0', json_string_length(description))))
            goto fail;

        error = "Could not allocate MCP catalog";
        if (json_object_set_new(seen, qualified, json_true()) != 0) goto fail;
        json_t *entry = json_pack("{s:s,s:{s:s,s:O}}", "type", "function",
                                  "function", "name", qualified, "parameters", schema);
        if (!entry) goto fail;
        if (description && json_object_set(json_object_get(entry, "function"), "description", description) != 0) {
            json_decref(entry);
            goto fail;
        }
        if (json_array_append_new(catalog, entry) != 0) goto fail;
    }

    size_t remaining = MP_CAP;
    error = "MCP catalog exceeds size limit";
    if (json_dump_callback(catalog, count_bytes, &remaining, JSON_COMPACT) != 0) goto fail;
    json_decref(seen);
    return catalog;

fail:
    json_decref(seen);
    json_decref(catalog);
    if (err) *err = error;
    return NULL;
}
