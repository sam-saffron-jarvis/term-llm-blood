#include "internal/config/scalar.h"
#include <stdlib.h>
#include <string.h>

/* Match the line breaks libyaml recognizes, including CRLF as one break. */
static size_t line_break_width(const char *data, size_t len, size_t at) {
    size_t remaining = len - at;
    if (!remaining) return 0;
    if (data[at] == '\r') return remaining >= 2 && data[at + 1] == '\n' ? 2 : 1;
    if (data[at] == '\n') return 1;
    if (remaining >= 2 && memcmp(data + at, "\xc2\x85", 2) == 0) return 2;
    if (remaining >= 3 && memcmp(data + at, "\xe2\x80", 2) == 0 &&
        (data[at + 2] == '\xa8' || data[at + 2] == '\xa9')) return 3;
    return 0;
}

static size_t line_break_before(const char *data, size_t len, size_t at) {
    for (size_t width = at >= 3 ? 3 : at; width; --width) {
        if (line_break_width(data, len, at - width) == width) return width;
    }
    return 0;
}

static size_t bom_size(const char *data, size_t len) {
    return len >= 3 && memcmp(data, "\xef\xbb\xbf", 3) == 0 ? 3 : 0;
}

/* For a block insertion follow the existing key's line ending, or use the
 * preceding line when that key ends at EOF. For append, use the last ending. */
static const char *line_ending(const char *data, size_t len, size_t at, size_t *width) {
    for (size_t i = at; i < len; ++i) {
        *width = line_break_width(data, len, i);
        if (*width) return data + i;
    }
    for (size_t i = at; i; --i) {
        *width = line_break_before(data, len, i);
        if (*width) return data + i - *width;
    }
    *width = 1;
    return "\n";
}

static char *put(char *dst, const char *data, size_t len) {
    memcpy(dst, data, len);
    return dst + len;
}

bool config_scalar_patch(const char *data, size_t len, const config_scalar_key *key, const config_scalar_site *site,
               const char *encoded, char **result, size_t *result_len) {
    if (len > CONFIG_SCALAR_LIMIT || !key->count || key->count > 4 ||
        site->start > site->end || site->end > len) return false;

    size_t at = site->start, end = site->end, depth = site->depth;
    size_t encoded_len = strlen(encoded), inserted = encoded_len;
    if (!encoded_len || encoded_len > CONFIG_SCALAR_LIMIT) return false;

    const char *newline = NULL;
    size_t nl = 0, indent = 0;
    bool leading_break = false, comma = false, space = false;
    if (site->action == CONFIG_SCALAR_REPLACE) {
        if (depth != key->count || at == end) return false;
        /* A comment may follow a quoted value without whitespace. Plain
         * replacements need a separator or '#' would join the scalar. */
        space = encoded[0] != '"' && end < len && data[end] == '#';
        inserted += space;
    } else {
        if (at != end || depth >= key->count) return false;
        switch (site->action) {
        case CONFIG_SCALAR_BLOCK: {
            indent = site->indent;
            if (indent > at || at == len) return false;
            size_t line = at - indent;
            if (line != bom_size(data, len) && !line_break_before(data, len, line)) {
                return false;
            }
            for (size_t i = line; i < at; ++i) {
                if (data[i] != ' ') return false;
            }
            newline = line_ending(data, len, at, &nl);
            inserted += nl + indent;
            break;
        }
        case CONFIG_SCALAR_FLOW:
            if (!at || at == len || data[at - 1] != '{') return false;
            comma = site->nonempty;
            space = data[at] == '#' || (comma && data[at] != ' ' && data[at] != '\t' &&
                                         !line_break_width(data, len, at));
            inserted += comma + space;
            break;
        case CONFIG_SCALAR_APPEND:
            if (depth) return false;
            at = end = len;
            leading_break = len > bom_size(data, len) && !line_break_before(data, len, len);
            newline = line_ending(data, len, len, &nl);
            inserted += nl * (leading_break ? 2 : 1);
            break;
        default:
            return false;
        }
    }

    size_t lengths[4];
    for (size_t i = depth; i < key->count; ++i) {
        size_t n = strlen(key->part[i]);
        if (n == 0 || n > 128) return false;
        for (size_t j = 0; j < n; ++j) {
            char c = key->part[i][j];
            if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                  (c >= '0' && c <= '9') || c == '_' || c == '-')) return false;
        }
        lengths[i] = n;
        inserted += n + 2; /* key and ": " */
        if (i == 1 && key->count >= 3) inserted += 2; /* quoted provider name */
        if (i + 1 < key->count) inserted += 2; /* braces around next path component */
    }

    size_t preserved = len - (end - at);
    if (inserted > CONFIG_SCALAR_LIMIT - preserved) return false;
    size_t total = preserved + inserted;
    char *output = malloc(total + 1);
    if (!output) return false;

    char *dst = put(output, data, at);
    if (leading_break) dst = put(dst, newline, nl);
    for (size_t i = depth; i < key->count; ++i) {
        /* Provider names can look like YAML booleans, numbers, or punctuation. */
        bool quote = i == 1 && key->count >= 3;
        if (quote) *dst++ = '"';
        dst = put(dst, key->part[i], lengths[i]);
        if (quote) *dst++ = '"';
        dst = put(dst, ": ", 2);
        if (i + 1 < key->count) *dst++ = '{';
    }
    dst = put(dst, encoded, encoded_len);
    for (size_t i = depth + 1; i < key->count; ++i) *dst++ = '}';
    if (comma) *dst++ = ',';
    if (space) *dst++ = ' ';
    if (newline) dst = put(dst, newline, nl);
    memset(dst, ' ', indent);
    dst = put(dst + indent, data + end, len - end);
    *dst = '\0';
    *result = output;
    *result_len = total;
    return true;
}
