#define _GNU_SOURCE
#include "internal/tools/local_tools.h"
#include "internal/tools/workspace/read.h"
#include "internal/codemode/code.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FILE_LIMIT (1024u * 1024u)
#define READ_BYTES (50u * 1024u)
#define READ_LINES 2000u

static const char *file_path_arg(json_t *args, const char **err) {
    json_t *value = json_object_get(args, "path");
    const char *path = json_string_value(value);
    if (!path || !*path || strlen(path) != json_string_length(value)) {
        *err = "path must be a nonempty string without NUL bytes";
        return NULL;
    }
    return path;
}

// Validate a UTF-8 sequence, including the constraints on its first continuation.
static size_t utf8_width(const unsigned char *p, size_t len) {
    unsigned c = p[0];
    if (c < 0x80) return 1;
    if (c < 0xc2 || c > 0xf4) return 0;
    size_t width = c < 0xe0 ? 2 : c < 0xf0 ? 3 : 4;
    if (len < width) return 0;
    if ((c == 0xe0 && p[1] < 0xa0) || (c == 0xed && p[1] >= 0xa0) ||
        (c == 0xf0 && p[1] < 0x90) || (c == 0xf4 && p[1] >= 0x90)) return 0;
    for (size_t i = 1; i < width; ++i)
        if ((p[i] & 0xc0) != 0x80) return 0;
    return width;
}

char *workspace_read_text(const char *bytes, size_t len, const char **err) {
    const unsigned char *p = (const unsigned char *)bytes;
    char *text = malloc(4 * len + 1);
    if (!text) {
        *err = "out of memory";
        return NULL;
    }
    char *out = text;
    size_t next_stop = 0;
    for (size_t i = 0; i < len;) {
        if (i >= next_stop) {
            if (cm_local_stop()) {
                free(text);
                *err = "read interrupted";
                return NULL;
            }
            next_stop = i + 1024;
        }
        size_t width = utf8_width(p + i, len - i);
        unsigned c = p[i];
        if (!width) {
            memcpy(out, "\xef\xbf\xbd", 3);
            out += 3;
            ++i;
            continue;
        }
        if (width == 2 && c == 0xc2) c = p[i + 1];
        if ((width == 1 && c < 0x20 && c != '\t' && c != '\n') ||
            (width == 1 && c == 0x7f) ||
            (width == 2 && p[i] == 0xc2 && c <= 0x9f)) {
            static const char hex[] = "0123456789abcdef";
            *out++ = '\\';
            *out++ = 'x';
            *out++ = hex[c >> 4];
            *out++ = hex[c & 15];
        } else {
            memcpy(out, p + i, width);
            out += width;
        }
        i += width;
    }
    *out = '\0';
    return text;
}

static bool append_read(char *out, size_t *used, const char *p, size_t len) {
    size_t room = READ_BYTES - *used;
    size_t take = len < room ? len : room;
    memcpy(out + *used, p, take);
    *used += take;
    return take == len;
}

static char *read_lines(int fd, json_t *args, const char **err) {
    const char *path = file_path_arg(args, err);
    if (!path) return NULL;
    json_t *start_arg = json_object_get(args, "start_line");
    json_t *end_arg = json_object_get(args, "end_line");
    if ((start_arg && !json_is_integer(start_arg)) ||
        (end_arg && !json_is_integer(end_arg))) {
        *err = "start_line and end_line must be integers";
        return NULL;
    }
    json_int_t start = json_integer_value(start_arg), end = json_integer_value(end_arg);
    if (start < 1) start = 1;

    size_t len;
    char *data = fd < 0 ? lt_load(path, FILE_LIMIT, &len, err)
                        : workspace_read_fd(fd, FILE_LIMIT, &len, err);
    if (!data) return NULL;
    if (memchr(data, '\0', len < 512 ? len : 512)) {
        free(data);
        *err = "file appears to be binary";
        return NULL;
    }

    char out[READ_BYTES + 128];
    size_t used = 0, selected = 0, pos = 0;
    json_int_t line = 1;
    bool truncated = false, total_known = false;
    for (;;) {
        if (((line - 1) & 255) == 0 && cm_local_stop()) {
            free(data);
            *err = "read interrupted";
            return NULL;
        }
        const char *p = data + pos;
        const char *newline = memchr(p, '\n', len - pos);
        size_t width = newline ? (size_t)(newline - p) : len - pos;
        if (line >= start && (end <= 0 || line <= end)) {
            if (++selected > READ_LINES) {
                truncated = true;
                total_known = pos == len;
                break;
            }
            char prefix[32];
            size_t n = (size_t)snprintf(prefix, sizeof(prefix), "%s%" JSON_INTEGER_FORMAT ": ",
                                        selected == 1 ? "" : "\n", line);
            if (!append_read(out, &used, prefix, n) || !append_read(out, &used, p, width)) {
                truncated = true;
                total_known = pos == len;
                break;
            }
        }
        if (!newline) {
            total_known = true;
            break;
        }
        if (end > 0 && line >= start && line >= end) break;
        pos += width + 1;
        ++line;
    }
    free(data);

    if (total_known && start > line) {
        *err = "start_line exceeds file length";
        return NULL;
    }
    if (!selected) {
        static const char empty[] = "No content in requested range.";
        return workspace_read_text(empty, sizeof(empty) - 1, err);
    }
    if (truncated) {
        if (total_known)
            used += (size_t)snprintf(out + used, sizeof(out) - used,
                "\n\n[Output truncated. Total lines: %" JSON_INTEGER_FORMAT ". Use start_line/end_line for pagination.]", line);
        else
            used += (size_t)snprintf(out + used, sizeof(out) - used,
                "\n\n[Output truncated. Use start_line/end_line for pagination.]");
    }
    return workspace_read_text(out, used, err);
}

LT_TOOL(read_file) {
    return read_lines(-1, args, err);
}

char *workspace_read_lines(int fd, json_t *args, const char **err) {
    if (fd >= 0) return read_lines(fd, args, err);
    *err = "invalid workspace read descriptor";
    return NULL;
}

LT_TOOL(write_file) {
    const char *path = file_path_arg(args, err);
    if (!path) return NULL;
    json_t *value = json_object_get(args, "content");
    const char *content = json_string_value(value);
    if (!content) {
        *err = "content must be a string";
        return NULL;
    }
    size_t len = json_string_length(value);
    if (len > FILE_LIMIT) {
        *err = "content exceeds the 1 MiB file limit";
        return NULL;
    }
    char *result;
    if (asprintf(&result, "Wrote %zu bytes.", len) < 0) {
        *err = "out of memory";
        return NULL;
    }
    if (lt_save(path, content, len, err) != 0) {
        free(result);
        return NULL;
    }
    return result;
}
