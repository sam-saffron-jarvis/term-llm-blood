#include "internal/codemode/code.h"

#include <stdlib.h>
#include <string.h>

// Return the width of a UTF-8 scalar, or zero for invalid input. Check
// continuation bytes in order so a short string stops at its terminator.
static size_t scalar_width(const unsigned char *s) {
    unsigned char lead = s[0];
    if (lead < 0x80) return 1;

    size_t width;
    if (lead >= 0xc2 && lead <= 0xdf) width = 2;
    else if (lead >= 0xe0 && lead <= 0xef) width = 3;
    else if (lead >= 0xf0 && lead <= 0xf4) width = 4;
    else return 0;

    for (size_t i = 1; i < width; i++) {
        unsigned char ch = s[i];
        if (ch < 0x80 || ch > 0xbf) return 0;
        if (i == 1 && ((lead == 0xe0 && ch < 0xa0) ||
                       (lead == 0xed && ch > 0x9f) ||
                       (lead == 0xf0 && ch < 0x90) ||
                       (lead == 0xf4 && ch > 0x8f))) return 0;
    }
    return width;
}

// JSON_COMPACT emits UTF-8 directly and escapes only special ASCII bytes.
static size_t escaped_width(unsigned char lead, size_t width) {
    switch (lead) {
    case '"': case '\\': case '\b': case '\f': case '\n': case '\r': case '\t':
        return 2;
    default:
        return lead < 0x20 ? 6 : width;
    }
}

char *cm_tool_reply(const char *text, bool is_error, bool timed_out) {
    static const char marker[] = " [truncated]";
    const size_t marker_len = sizeof(marker) - 1;
    const size_t overhead = sizeof("{\"text\":\"\",\"isError\":false,\"timedOut\":false}") - 1
                            - is_error - timed_out;
    const size_t wire_room = CM_MAX_REPLY - overhead;
    size_t used = 0, encoded = 0, marked = 0;
    if (!text) return NULL;

    while (text[used]) {
        const unsigned char *s = (const unsigned char *)text + used;
        size_t width = scalar_width(s);
        if (!width) return NULL;
        size_t escaped = escaped_width(*s, width);
        if (used + width > CM_MAX_REPLY_TEXT || encoded + escaped > wire_room)
            break;
        used += width;
        encoded += escaped;
        // Remember the last complete prefix that leaves room for the marker.
        if (used + marker_len <= CM_MAX_REPLY_TEXT && encoded + marker_len <= wire_room)
            marked = used;
    }

    json_t *value;
    if (text[used]) {
        char clipped[CM_MAX_REPLY_TEXT];
        memcpy(clipped, text, marked);
        memcpy(clipped + marked, marker, marker_len);
        value = json_stringn(clipped, marked + marker_len);
    } else {
        value = json_stringn(text, used);
    }
    if (!value) return NULL;

    json_t *reply = json_object();
    if (!reply) {
        json_decref(value);
        return NULL;
    }
    char *wire = NULL;
    if (json_object_set_new(reply, "text", value) == 0 &&
        json_object_set_new(reply, "isError", json_boolean(is_error)) == 0 &&
        json_object_set_new(reply, "timedOut", json_boolean(timed_out)) == 0)
        wire = json_dumps(reply, JSON_COMPACT | JSON_SORT_KEYS);
    json_decref(reply);

    if (wire && strlen(wire) > CM_MAX_REPLY) {
        free(wire);
        return NULL;
    }
    return wire;
}
