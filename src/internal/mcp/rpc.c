#include "internal/mcp/mcp.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>

#define MAX_INTERLEAVED 64

static bool rpc_string_is(json_t *value, const char *expected) {
    size_t len = strlen(expected);
    return json_is_string(value) && json_string_length(value) == len &&
           memcmp(json_string_value(value), expected, len) == 0;
}

static int rpc_write(Mp *s, json_t *message, uint64_t end, const char **err) {
    char *line = json_dumps(message, JSON_COMPACT);
    if (!line) {
        *err = "cannot encode MCP message";
        return -1;
    }
    int status = mp_write(s, line, end, err);
    free(line);
    return status;
}

static json_t *rpc_stdio_response(Mp *s, uint64_t end, const char **err) {
    unsigned skipped = 0;
    for (;;) {
        char *line = mp_read(s, end, err);
        if (!line) return NULL;
        json_t *message = json_loads(line, JSON_REJECT_DUPLICATES, NULL);
        free(line);
        if (!rpc_string_is(json_object_get(message, "jsonrpc"), "2.0")) {
            json_decref(message);
            *err = "invalid MCP JSON-RPC message";
            return NULL;
        }

        json_t *method = json_object_get(message, "method");
        if (!method) return message;
        json_t *id = json_object_get(message, "id");
        if (!json_is_string(method) || json_object_get(message, "result") ||
            json_object_get(message, "error") ||
            (id && !json_is_string(id) && !json_is_integer(id))) {
            json_decref(message);
            *err = "invalid MCP JSON-RPC request";
            return NULL;
        }
        if (skipped++ >= MAX_INTERLEAVED) {
            json_decref(message);
            *err = "too many interleaved MCP messages";
            return NULL;
        }
        // Notifications have no ID and must not be answered.
        if (!id) {
            json_decref(message);
            continue;
        }
        json_t *reply;
        if (rpc_string_is(method, "ping")) {
            reply = json_pack("{s:s,s:O,s:{}}", "jsonrpc", "2.0", "id", id, "result");
        } else {
            reply = json_pack("{s:s,s:O,s:{s:i,s:s}}", "jsonrpc", "2.0", "id", id,
                              "error", "code", -32601, "message", "Method not found");
        }
        json_decref(message);
        if (!reply) {
            *err = "cannot construct MCP reply";
            return NULL;
        }
        int status = rpc_write(s, reply, end, err);
        json_decref(reply);
        if (status < 0) return NULL;
    }
}

static json_t *rpc_result(json_t *response, json_int_t expected, const char **err) {
    json_t *id = json_object_get(response, "id");
    json_t *result = json_object_get(response, "result");
    json_t *error = json_object_get(response, "error");
    if (!rpc_string_is(json_object_get(response, "jsonrpc"), "2.0") ||
        json_object_get(response, "method") || !json_is_integer(id) ||
        json_integer_value(id) != expected || (!!result == !!error)) {
        *err = "invalid MCP JSON-RPC response";
        return NULL;
    }
    if (error) {
        if (!json_is_integer(json_object_get(error, "code")) ||
            !json_is_string(json_object_get(error, "message"))) {
            *err = "invalid MCP JSON-RPC error";
        } else {
            *err = "MCP server returned a JSON-RPC error";
        }
        return NULL;
    }
    return json_incref(result);
}

json_t *mp_rpc(Mp *s, const char *method, json_t *params, bool notify,
               uint64_t end, const char **err) {
    if (!notify && s->seq == UINT_MAX) {
        *err = "MCP request IDs exhausted";
        return NULL;
    }
    json_int_t id = notify ? 0 : ++s->seq;
    json_t *request = json_pack("{s:s,s:s}", "jsonrpc", "2.0", "method", method);
    if (!request || (!notify && json_object_set_new(request, "id", json_integer(id)) < 0) ||
        (params && json_object_set(request, "params", params) < 0)) {
        json_decref(request);
        *err = "cannot construct MCP request";
        return NULL;
    }

    // Each call sends exactly once. A transport failure may already have executed it.
    json_t *response;
    if (s->http) {
        response = mp_http(s, request, end, err);
        json_decref(request);
        if (!response || notify) return response;
    } else {
        int status = rpc_write(s, request, end, err);
        json_decref(request);
        if (status < 0) return NULL;
        if (notify) return json_null();
        response = rpc_stdio_response(s, end, err);
        if (!response) return NULL;
    }
    json_t *result = rpc_result(response, id, err);
    json_decref(response);
    return result;
}
