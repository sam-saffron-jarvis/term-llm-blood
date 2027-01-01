#include "internal/mcp/mcp.h"

#include <stdlib.h>
#include <string.h>

static json_t *decode_object(const char *data, size_t len) {
    // Require the entire frame to be one object, without ambiguous duplicate keys.
    if (memchr(data, '\0', len)) return NULL;
    json_t *obj = json_loadb(data, len, JSON_REJECT_DUPLICATES, NULL);
    if (json_is_object(obj)) return obj;
    json_decref(obj);
    return NULL;
}

static bool matches_id(json_t *obj, json_t *id) {
    // Server requests can use the same ID in the opposite direction.
    if (json_object_get(obj, "method")) return false;
    json_t *got = json_object_get(obj, "id");
    return json_is_integer(got) && json_integer_value(got) == json_integer_value(id);
}

json_t *mp_http_decode(const char *data, size_t len, json_t *id, const char **err) {
    *err = NULL;
    if (len > MP_CAP) {
        *err = "MCP HTTP response too large";
        return NULL;
    }
    if (!json_is_integer(id)) {
        *err = "Invalid MCP HTTP request ID";
        return NULL;
    }
    if (!data || !len) {
        *err = "No matching MCP HTTP response";
        return NULL;
    }
    size_t first = 0;
    while (first < len && (data[first] == ' ' || data[first] == '\t' ||
                           data[first] == '\r' || data[first] == '\n')) ++first;
    if (first < len && (data[first] == '{' || data[first] == '[')) {
        json_t *obj = decode_object(data, len);
        if (obj && matches_id(obj, id)) return obj;
        *err = obj ? "No matching MCP HTTP response" : "Invalid MCP HTTP response JSON";
        json_decref(obj);
        return NULL;
    }

    // SSE frames end on an empty line; each data field contributes one line.
    size_t pos = len >= 3 && memcmp(data, "\xef\xbb\xbf", 3) == 0 ? 3 : 0;
    size_t used = 0;
    char *frame = NULL;
    json_t *response = NULL;
    while (pos < len) {
        size_t start = pos;
        while (pos < len && data[pos] != '\r' && data[pos] != '\n') ++pos;
        if (pos == len) break;
        size_t end = pos++;
        if (data[end] == '\r' && pos < len && data[pos] == '\n') ++pos;
        if (start == end) {
            if (used > 1) {
                json_t *obj = decode_object(frame, used - 1);
                if (!obj) {
                    *err = "Invalid MCP HTTP event JSON";
                    break;
                }
                if (matches_id(obj, id)) {
                    response = obj;
                    break;
                }
                json_decref(obj);
            }
            used = 0;
            continue;
        }
        if (end - start < 4 || memcmp(data + start, "data", 4) != 0) continue;
        size_t value = start + 4;
        if (value < end) {
            if (data[value++] != ':') continue;
            if (value < end && data[value] == ' ') ++value;
        }
        if (!frame) {
            // A field value plus its appended LF fits within the consumed input line.
            frame = malloc(len);
            if (!frame) {
                *err = "Could not allocate MCP HTTP event buffer";
                break;
            }
        }
        memcpy(frame + used, data + value, end - value);
        used += end - value;
        frame[used++] = '\n';
    }
    free(frame);
    if (!response && !*err) *err = "No matching MCP HTTP response";
    return response;
}
