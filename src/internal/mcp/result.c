#include "internal/mcp/mcp.h"

#include <stdlib.h>
#include <string.h>

typedef struct {
    char *text;
    size_t len, cap;
    const char *err;
} ResultText;

static int append_result(const char *s, size_t len, void *data) {
    ResultText *out = data;
    if (len > MP_CAP - out->len) {
        out->err = "MCP tool output is too large";
        return -1;
    }
    size_t need = out->len + len + 1;
    if (need > out->cap) {
        size_t cap = out->cap ? out->cap : 128;
        while (cap < need && cap < MP_CAP) cap *= 2;
        if (cap < need) cap = need;
        char *text = realloc(out->text, cap);
        if (!text) {
            out->err = "cannot allocate MCP tool output";
            return -1;
        }
        out->text = text;
        out->cap = cap;
    }
    memcpy(out->text + out->len, s, len);
    out->len += len;
    out->text[out->len] = '\0';
    return 0;
}

// Skip ANSI control strings (including OSC hyperlinks/clipboard data),
// not just their introducers. ST can be ESC backslash or UTF-8 U+009C.
static size_t skip_ansi(const unsigned char *s, size_t n, size_t i, unsigned cmd) {
    if (cmd == ']' || cmd == 'P' || cmd == 'X' || cmd == '^' || cmd == '_') {
        while (i < n) {
            if (cmd == ']' && s[i] == '\a') return i + 1;
            if (i + 1 < n && ((s[i] == 0x1b && s[i + 1] == '\\') ||
                              (s[i] == 0xc2 && s[i + 1] == 0x9c))) return i + 2;
            i++;
        }
    } else if (cmd == '[') {
        while (i < n && s[i] >= 0x20 && s[i] <= 0x3f) i++;
        if (i < n && s[i] >= 0x40 && s[i] <= 0x7e) i++;
    }
    return i;
}

static int append_clean(ResultText *out, const char *text, size_t n) {
    const unsigned char *s = (const unsigned char *)text;
    size_t start = 0;
    for (size_t i = 0; i < n;) {
        unsigned c = s[i];
        bool c1 = c == 0xc2 && i + 1 < n && s[i + 1] >= 0x80 && s[i + 1] <= 0x9f;
        if ((c >= 0x20 && c != 0x7f && !c1) || c == '\n' || c == '\t') {
            i++;
            continue;
        }
        if (i > start && append_result(text + start, i - start, out)) return -1;
        i++;
        if (c1) {
            i = skip_ansi(s, n, i + 1, s[i] - 0x40);
        } else if (c == 0x1b && i < n) {
            unsigned cmd = s[i];
            if (cmd >= 0x20 && cmd <= 0x2f) {
                while (i < n && s[i] >= 0x20 && s[i] <= 0x2f) i++;
                if (i < n && s[i] >= 0x30 && s[i] <= 0x7e) i++;
            } else if (cmd >= 0x30 && cmd <= 0x7e) {
                i = skip_ansi(s, n, i + 1, cmd);
            }
        }
        start = i;
    }
    return append_result(text + start, n - start, out);
}

char *mp_result(json_t *result, bool *failed, const char **err) {
    ResultText out = {0};
    bool unsupported = false;
    size_t raw = 0;
    if (err) *err = NULL;
    if (failed) *failed = json_is_true(json_object_get(result, "isError"));
    json_t *content = json_object_get(result, "content");
    if (!json_is_object(result) || (content && !json_is_array(content))) {
        out.err = "invalid MCP tool result";
        goto fail;
    }

    size_t idx;
    json_t *part;
    json_array_foreach(content, idx, part) {
        json_t *type = json_object_get(part, "type");
        json_t *text = json_object_get(part, "text");
        if (json_string_length(type) != 4 || strcmp(json_string_value(type), "text") ||
            !json_is_string(text)) {
            unsupported = true;
            continue;
        }
        size_t len = json_string_length(text);
        if (len > MP_CAP - raw) {
            out.err = "MCP tool output is too large";
            goto fail;
        }
        raw += len;
        if (append_clean(&out, json_string_value(text), len)) goto fail;
    }

    if (out.len == 0) {
        json_t *structured = json_object_get(result, "structuredContent");
        if (structured) {
            if (json_dump_callback(structured, append_result, &out,
                                   JSON_COMPACT | JSON_ENCODE_ANY | JSON_ENSURE_ASCII)) goto fail;
        } else {
            const char *placeholder = unsupported ? "[unsupported MCP content omitted]" : "";
            if (append_result(placeholder, strlen(placeholder), &out)) goto fail;
        }
    }
    return out.text;

fail:
    free(out.text);
    if (err) *err = out.err ? out.err : "cannot encode MCP tool output";
    return NULL;
}
