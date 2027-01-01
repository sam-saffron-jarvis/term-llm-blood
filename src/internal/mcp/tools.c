#include "internal/mcp/mcp.h"

#include <string.h>

#define MP_TOOL_PAGES 64u
#define MP_TOOL_COUNT 10000u
#define MP_CURSOR_BYTES 4096u

static bool valid_tool(json_t *tool) {
    if (!json_is_object(tool)) return false;
    json_t *name = json_object_get(tool, "name");
    json_t *description = json_object_get(tool, "description");
    json_t *output = json_object_get(tool, "outputSchema");
    return json_is_string(name) && json_string_length(name) > 0 &&
           !memchr(json_string_value(name), '\0', json_string_length(name)) &&
           json_is_object(json_object_get(tool, "inputSchema")) &&
           (!description || json_is_string(description)) &&
           (!output || json_is_object(output));
}

json_t *mp_tools(Mp *s, uint64_t end, const char **err) {
    json_t *all = json_array();
    json_t *names = json_object();
    json_t *cursors = json_object();
    json_t *params = NULL;
    json_t *page = NULL;
    const char *failure = "MCP tool list allocation failed";
    if (!all || !names || !cursors) goto done;

    for (unsigned i = 0; i < MP_TOOL_PAGES; i++) {
        page = mp_rpc(s, "tools/list", params, false, end, err);
        json_decref(params);
        params = NULL;
        if (!page) {
            failure = NULL; // Preserve the RPC error.
            goto done;
        }

        json_t *tools = json_object_get(page, "tools");
        json_t *next = json_object_get(page, "nextCursor");
        if (!json_is_object(page) || !json_is_array(tools)) {
            failure = "invalid MCP tools/list result";
            goto done;
        }
        if (json_array_size(tools) > MP_TOOL_COUNT - json_array_size(all)) {
            failure = "MCP tool list exceeds tool limit";
            goto done;
        }

        size_t index;
        json_t *tool;
        json_array_foreach(tools, index, tool) {
            if (!valid_tool(tool)) {
                failure = "invalid MCP tool definition";
                goto done;
            }
            const char *name = json_string_value(json_object_get(tool, "name"));
            if (json_object_get(names, name)) {
                failure = "duplicate MCP tool name";
                goto done;
            }
            if (json_object_set_new(names, name, json_true()) != 0 ||
                json_array_append(all, tool) != 0)
                goto done;
        }

        if (next && (!json_is_string(next) || json_string_length(next) > MP_CURSOR_BYTES)) {
            failure = "invalid MCP tool list cursor";
            goto done;
        }
        size_t len = json_string_length(next);
        if (!len) {
            json_decref(page);
            json_decref(cursors);
            json_decref(names);
            return all;
        }

        const char *cursor = json_string_value(next);
        if (json_object_getn(cursors, cursor, len)) {
            failure = "repeated MCP tool list cursor";
            goto done;
        }
        if (i + 1 == MP_TOOL_PAGES) {
            failure = "MCP tool list exceeds page limit";
            goto done;
        }
        if (json_object_setn_new(cursors, cursor, len, json_true()) != 0) goto done;
        params = json_object();
        if (!params || json_object_set(params, "cursor", next) != 0) goto done;
        json_decref(page);
        page = NULL;
    }

done:
    if (failure && err) *err = failure;
    json_decref(page);
    json_decref(params);
    json_decref(cursors);
    json_decref(names);
    json_decref(all);
    return NULL;
}
