#include "internal/mcp/mcp.h"

#include <string.h>

static const char *const versions[] = {
    "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05",
};

int mp_init(Mp *s, uint64_t end, const char **err)
{
    s->version[0] = '\0';
    json_t *params = json_pack("{s:s,s:{},s:{s:s,s:s}}",
                               "protocolVersion", versions[0],
                               "capabilities",
                               "clientInfo", "name", "term-llm", "version", "1.0.0");
    if (!params) {
        *err = "Cannot allocate MCP initialization request";
        return -1;
    }

    json_t *result = mp_rpc(s, "initialize", params, false, end, err);
    json_decref(params);
    if (!result)
        return -1;

    json_t *protocol = json_object_get(result, "protocolVersion");
    const char *offered = json_string_value(protocol);
    const char *negotiated = NULL;
    for (size_t i = 0; offered && i < sizeof(versions) / sizeof(versions[0]); ++i) {
        size_t len = strlen(versions[i]);
        if (json_string_length(protocol) == len && memcmp(offered, versions[i], len) == 0) {
            negotiated = versions[i];
            break;
        }
    }
    if (!negotiated) {
        json_decref(result);
        *err = "Unsupported MCP protocol version";
        return -1;
    }
    json_t *capabilities = json_object_get(result, "capabilities");
    bool has_tools = json_is_object(json_object_get(capabilities, "tools"));
    s->listing = json_pack("{s:s,s:o}", "server", s->name, "init", result);
    if (!has_tools) {
        *err = "MCP server does not advertise tools capability";
        return -1;
    }

    // The HTTP transport needs the negotiated version for this notification too.
    strcpy(s->version, negotiated);
    result = mp_rpc(s, "notifications/initialized", NULL, true, end, err);
    if (!result) {
        s->version[0] = '\0';
        return -1;
    }
    json_decref(result);
    return 0;
}
