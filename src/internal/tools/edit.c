#define _GNU_SOURCE
#include "internal/tools/local_tools.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define EDIT_LIMIT (8u * 1024u * 1024u)
#define SEARCH_LIMIT (256u * 1024u)
#define EXACT_LIMIT (256u * 1024u)
#define LINE_LIMIT 131072u
#define COMPARE_LIMIT (64u * 1024u * 1024u)
#define MARKER "<<<elided>>>"
#define ANCHOR_LIMIT 32u

struct span { size_t start, end; };
struct line { size_t start, body_end, next, left, right; };
enum match { NONE, UNIQUE, AMBIGUOUS, TOO_COMPLEX };

static const char *find_bytes(const char *s, size_t lo, size_t hi,
                              const char *key, size_t n)
{
    if (lo > hi || n > hi - lo) return NULL;
    return memmem(s + lo, hi - lo, key, n);
}

// Recognize a complete block of line bodies with literal internal separators.
// The source's final terminator is outside the search payload.
static bool line_block_end(const char *s, size_t len, size_t start,
                           size_t end, size_t *next)
{
    if (start && s[start - 1] != '\n') return false;
    if (end == len) {
        if (s[end - 1] == '\n') return false; // No phantom line after final LF.
        *next = end;
    } else if (s[end] == '\n' && s[end - 1] != '\r') {
        *next = end + 1;
    } else if (len - end >= 2 && s[end] == '\r' && s[end + 1] == '\n') {
        *next = end + 2;
    } else {
        return false;
    }
    return true;
}

static enum match exact_match(const char *s, size_t len, const char *old,
                              size_t n, struct span *found)
{
    const char *p = find_bytes(s, 0, len, old, n);
    if (!p) return NONE;
    enum match result = NONE;
    size_t budget = COMPARE_LIMIT;
    do {
        size_t start = (size_t)(p - s), next;
        if (n > budget) return TOO_COMPLEX;
        budget -= n;
        if (line_block_end(s, len, start, start + n, &next)) {
            if (result == UNIQUE) return AMBIGUOUS;
            *found = (struct span){start, next};
            result = UNIQUE;
        }
        // Resume at the next line start, including overlapping blocks.
        const char *nl = memchr(p, '\n', len - start);
        if (!nl) break;
        p = find_bytes(s, (size_t)(nl - s) + 1, len, old, n);
    } while (p);
    return result;
}

// Go's strings.TrimSpace recognizes Unicode White_Space, not only ASCII tabs.
static size_t space_width(const unsigned char *p, size_t n)
{
    if (!n) return 0;
    if (p[0] == ' ' || (p[0] >= '\t' && p[0] <= '\r')) return 1;
    if (n >= 2 && p[0] == 0xc2 && (p[1] == 0x85 || p[1] == 0xa0)) return 2;
    if (n < 3) return 0;
    if (p[0] == 0xe1 && p[1] == 0x9a && p[2] == 0x80) return 3;
    if (p[0] == 0xe2 && p[1] == 0x80 &&
        ((p[2] >= 0x80 && p[2] <= 0x8a) || p[2] == 0xa8 || p[2] == 0xa9 || p[2] == 0xaf)) return 3;
    if (p[0] == 0xe2 && p[1] == 0x81 && p[2] == 0x9f) return 3;
    return p[0] == 0xe3 && p[1] == 0x80 && p[2] == 0x80 ? 3 : 0;
}

static struct span trimmed(const char *s, size_t lo, size_t hi)
{
    size_t n;
    while ((n = space_width((const unsigned char *)s + lo, hi - lo))) lo += n;
    while (hi > lo) {
        size_t last = hi - 1;
        while (last > lo && hi - last < 3 && ((unsigned char)s[last] & 0xc0) == 0x80) last--;
        if (space_width((const unsigned char *)s + last, hi - last) != hi - last) break;
        hi = last;
    }
    return (struct span){lo, hi};
}

static struct line *split_lines(const char *s, size_t len, size_t *count)
{
    size_t n = 1;
    for (size_t i = 0; i < len; i++) {
        if (s[i] == '\n' && ++n > LINE_LIMIT) return NULL;
    }
    struct line *lines = malloc(n * sizeof(*lines));
    if (!lines) return NULL;
    for (size_t i = 0, start = 0; i < n; i++) {
        const char *nl = memchr(s + start, '\n', len - start);
        size_t end = nl ? (size_t)(nl - s) : len;
        size_t next = end + (nl != NULL);
        struct span clean = trimmed(s, start, end);
        lines[i] = (struct line){start, end, next, clean.start, clean.end};
        start = next;
    }
    *count = n;
    return lines;
}

static size_t discard_blanks(struct line *lines, size_t n)
{
    size_t count = 0;
    for (size_t i = 0; i < n; i++) {
        if (lines[i].right != lines[i].left) lines[count++] = lines[i];
    }
    return count;
}

// Go computes byte-based Levenshtein similarity on trimmed lines. Charge the
// dynamic programming matrix against the same work budget as context matching.
static enum match similar(const char *a, size_t n, const char *b, size_t m, size_t *budget)
{
    if (n < m) return similar(b, m, a, n, budget);
    size_t allowed = n / 5;
    if (n - m > allowed) return NONE;
    if (!n) return UNIQUE;
    if (m > *budget / n) return TOO_COMPLEX;
    *budget -= n * m;
    size_t *row = malloc((m + 1) * sizeof(*row));
    if (!row) return TOO_COMPLEX;
    for (size_t j = 0; j <= m; j++) row[j] = j;
    for (size_t i = 1; i <= n; i++) {
        size_t diagonal = row[0];
        row[0] = i;
        for (size_t j = 1; j <= m; j++) {
            size_t above = row[j], left = row[j - 1];
            size_t distance = (above < left ? above : left) + 1;
            size_t substitute = diagonal + (a[i - 1] != b[j - 1]);
            row[j] = distance < substitute ? distance : substitute;
            diagonal = above;
        }
    }
    enum match result = row[m] <= allowed ? UNIQUE : NONE;
    free(row);
    return result;
}

static enum match context_match(const char *s, const struct line *lines, size_t n,
                                const char *old, const struct line *pattern, size_t m,
                                bool terminated, bool fuzzy, struct span *found, size_t *budget)
{
    if (!m || m > n) return NONE;
    for (size_t i = 0; i <= n - m; i++) {
        size_t j = 0;
        for (; j < m; j++) {
            const struct line *a = &lines[i + j], *b = &pattern[j];
            size_t an = a->right - a->left, bn = b->right - b->left;
            if (an >= *budget) return TOO_COMPLEX;
            *budget -= an + 1;
            if (an == bn && !memcmp(s + a->left, old + b->left, an)) continue;
            if (!fuzzy) break;
            enum match close = similar(s + a->left, an, old + b->left, bn, budget);
            if (close == TOO_COMPLEX) return close;
            if (close == NONE) break;
        }
        if (j == m) {
            const struct line *tail = &lines[i + m - 1];
            *found = (struct span){lines[i].start, terminated ? tail->next : tail->body_end};
            return UNIQUE;
        }
    }
    return NONE;
}

static enum match stripped_anchor(const char *s, size_t n, const char *old, size_t m,
                                  struct span *found, size_t *budget)
{
    size_t count, count_old;
    struct line *lines = split_lines(s, n, &count);
    struct line *pattern = split_lines(old, m, &count_old);
    enum match result = TOO_COMPLEX;
    if (lines && pattern && count_old == 1) {
        result = NONE;
        for (size_t i = 0; i < count; i++) {
            struct line line = lines[i];
            size_t size = line.right - line.left;
            if (size >= *budget) { result = TOO_COMPLEX; break; }
            *budget -= size + 1;
            size_t width = pattern[0].right - pattern[0].left;
            const char *hit = find_bytes(s, line.left, line.right, old + pattern[0].left, width);
            if (hit) {
                // Keep text before an inline match, but take the indentation
                // when the anchor was itself indented.
                size_t pos = (size_t)(hit - s);
                bool indented = (old[0] == ' ' || old[0] == '\t') && pos == line.left;
                *found = (struct span){indented ? line.start : pos, pos + width};
                result = UNIQUE;
                break;
            }
        }
    } else if (lines && pattern) {
        result = context_match(s, lines, count, old, pattern, count_old, false, false, found, budget);
        if (result == UNIQUE && found->end > found->start && s[found->end - 1] == '\r' && old[m - 1] != '\r') found->end--;
    }
    free(lines);
    free(pattern);
    return result;
}

static enum match elided_match(const char *s, size_t len, const char *old,
                               struct span *found, size_t *budget)
{
    size_t start = 0, end = 0, anchors = 0;
    for (const char *p = old;;) {
        const char *marker = strstr(p, "...");
        size_t n = marker ? (size_t)(marker - p) : strlen(p);
        struct span clean = trimmed(p, 0, n);
        if (clean.start != clean.end) {
            if (++anchors > ANCHOR_LIMIT || len - end >= *budget) return TOO_COMPLEX;
            *budget -= len - end + 1;
            const char *exact = find_bytes(s, end, len, p, n);
            struct span anchor;
            if (exact) {
                size_t pos = (size_t)(exact - s) - end;
                anchor = (struct span){pos, pos + n};
            } else {
                enum match result = stripped_anchor(s + end, len - end, p, n, &anchor, budget);
                if (result != UNIQUE) return result;
            }
            // Use the span matched in the file; its whitespace can differ.
            if (anchors == 1) start = end + anchor.start;
            end += anchor.end;
        }
        if (!marker) break;
        p = marker + 3;
    }
    if (anchors < 2) return NONE;
    *found = (struct span){start, end};
    return UNIQUE;
}

static enum match find_edit_match(const char *s, size_t len, const char *old,
                                  size_t n, struct span *found, bool *fuzzy)
{
    const char *exact = find_bytes(s, 0, len, old, n);
    if (exact) {
        *found = (struct span){(size_t)(exact - s), (size_t)(exact - s) + n};
        return UNIQUE;
    }
    *fuzzy = true;
    size_t count, m, budget = COMPARE_LIMIT;
    struct line *lines = split_lines(s, len, &count);
    struct line *pattern = split_lines(old, n, &m);
    enum match result = TOO_COMPLEX;
    if (lines && pattern) {
        bool terminated = old[n - 1] == '\n';
        result = context_match(s, lines, count, old, pattern, m, terminated, false, found, &budget);
        if (result == NONE) {
            size_t nonblank = discard_blanks(lines, count), search_nonblank = discard_blanks(pattern, m);
            result = context_match(s, lines, nonblank, old, pattern, search_nonblank, terminated,
                                   false, found, &budget);
            if (result == NONE && strstr(old, "...")) result = elided_match(s, len, old, found, &budget);
            if (result == NONE) {
                free(lines);
                free(pattern);
                lines = split_lines(s, len, &count);
                pattern = split_lines(old, n, &m);
                result = lines && pattern ? context_match(s, lines, count, old, pattern, m, terminated,
                                                          true, found, &budget) : TOO_COMPLEX;
            }
        }
    }
    free(lines);
    free(pattern);
    return result;
}

char *tool_edit_exact(const char *src, size_t n, const char *old, size_t old_n,
                    const char *text, size_t text_n, size_t *out_n, const char **err)
{
    *out_n = 0;
    if (!old_n) {
        *err = "SEARCH must not be empty";
        return NULL;
    }
    if (n > EXACT_LIMIT || old_n > EXACT_LIMIT || text_n > EXACT_LIMIT) {
        *err = "SEARCH/REPLACE input exceeds 256 KiB";
        return NULL;
    }
    if (memchr(src, 0, n) || memchr(old, 0, old_n) || memchr(text, 0, text_n)) {
        *err = "SEARCH/REPLACE does not accept NUL bytes";
        return NULL;
    }

    struct span found;
    enum match status = exact_match(src, n, old, old_n, &found);
    if (status != UNIQUE) {
        *err = status == AMBIGUOUS ? "SEARCH matches multiple complete blocks; add unique context" :
               status == TOO_COMPLEX ? "SEARCH match is too complex" :
               "SEARCH was not found as a complete line or block";
        return NULL;
    }

    // For replacement leave the original LF/CRLF (if any) in the suffix.
    // Deletion consumes it with the matched lines.
    size_t end = text_n ? found.start + old_n : found.end;
    size_t kept = n - (end - found.start), body = text_n;
    if (body > EXACT_LIMIT - kept) {
        *err = "edited file would exceed 256 KiB";
        return NULL;
    }
    char *edited = malloc(kept + body + 1);
    if (!edited) {
        *err = "could not allocate edited file";
        return NULL;
    }
    memcpy(edited, src, found.start);
    memcpy(edited + found.start, text, body);
    memcpy(edited + found.start + body, src + end, n - end);
    *out_n = kept + body;
    edited[*out_n] = '\0';
    return edited;
}

static size_t line_count(const char *s, size_t n)
{
    if (!n) return 0;
    size_t count = 1;
    for (size_t i = 0; i + 1 < n; i++) if (s[i] == '\n') count++;
    return count;
}

static char *edit_search(const char *old)
{
    char *search = malloc(strlen(old) + 1);
    if (!search) return NULL;
    char *out = search;
    for (const char *marker; (marker = strstr(old, MARKER)); old = marker + sizeof(MARKER) - 1) {
        size_t n = (size_t)(marker - old);
        memcpy(out, old, n);
        memcpy(out + n, "...", 3);
        out += n + 3;
    }
    strcpy(out, old);
    return search;
}

static int short_len(const char *s, struct span span, size_t limit)
{
    size_t size = span.end - span.start;
    if (size <= limit) return (int)size;
    // Keep the result valid UTF-8 even if the byte limit splits a rune.
    size = limit - 3;
    while (size && ((unsigned char)s[span.start + size] & 0xc0) == 0x80) size--;
    return (int)size;
}

static const char *edit_no_match(const char *search, size_t n)
{
    static _Thread_local char error[180];
    const char *prefix = "Error [EXECUTION_FAILED]: could not find old_text: search not found:";
    size_t lines = 1, first = n, last = 0, previous = 0;
    for (size_t i = 0; i < n; i++) {
        if (search[i] != '\n') continue;
        if (++lines == 2) first = i;
        previous = last;
        last = i + 1;
    }
    if (lines > 3) {
        struct span a = trimmed(search, 0, first), b = trimmed(search, last, n);
        if (b.start == b.end) b = trimmed(search, previous, last - 1);
        snprintf(error, sizeof(error), "%s %.*s%s ... %.*s%s", prefix,
                 short_len(search, a, 40), search + a.start, a.end - a.start > 40 ? "..." : "",
                 short_len(search, b, 40), search + b.start, b.end - b.start > 40 ? "..." : "");
    } else {
        struct span a = trimmed(search, 0, n);
        snprintf(error, sizeof(error), "%s %.*s%s", prefix,
                 short_len(search, a, 80), search + a.start, a.end - a.start > 80 ? "..." : "");
    }
    return error;
}

TOOL_HANDLER(edit_file)
{
    const char *path = tool_str(args, "path");
    const char *old = tool_str(args, "old_text");
    const char *text = tool_str(args, "new_text");
    size_t n = json_string_length(json_object_get(args, "old_text"));
    size_t new_len = json_string_length(json_object_get(args, "new_text"));
    if (!path || !*path || !old || !text ||
        strlen(path) != json_string_length(json_object_get(args, "path")) ||
        memchr(old, 0, n) || memchr(text, 0, new_len)) {
        *err = "edit_file requires a path, old_text and new_text without NUL bytes";
        return NULL;
    }
    if (!n) {
        *err = new_len ? "Error [EXECUTION_FAILED]: could not find old_text: search string is empty" :
                         "Error [INVALID_PARAMS]: provide either instructions or old_text/new_text";
        return NULL;
    }
    if (n > SEARCH_LIMIT || new_len > EDIT_LIMIT) {
        *err = "edit_file input is too large";
        return NULL;
    }

    char *resolved = tool_path(path, true, true, err);
    if (!resolved) return NULL;
    size_t len;
    char *s = NULL, *output = NULL, *edited = NULL, *search = NULL;
    ToolEditSnapshot *snapshot = tool_snapshot_open(resolved, EDIT_LIMIT, &s, &len, err);
    if (!snapshot) {
        if (tool_edit_missing(resolved)) {
            static _Thread_local char missing[PATH_MAX + 32];
            snprintf(missing, sizeof(missing), "Error [FILE_NOT_FOUND]: %s", resolved);
            *err = missing;
        }
        goto done;
    }
    if (memchr(s, 0, len)) {
        *err = "edit_file does not edit binary files";
        goto done;
    }

    search = edit_search(old);
    if (!search) {
        *err = "could not allocate search text";
        goto done;
    }
    n = strlen(search);
    struct span found;
    bool fuzzy = false;
    enum match status = find_edit_match(s, len, search, n, &found, &fuzzy);
    if (status != UNIQUE) {
        *err = status == TOO_COMPLEX ? "edit_file match is too complex" : edit_no_match(search, n);
        goto done;
    }
    size_t kept = len - (found.end - found.start);
    if (new_len > EDIT_LIMIT - kept) {
        *err = "edited file would exceed size limit";
        goto done;
    }
    edited = malloc(kept + new_len + 1);
    if (!edited) {
        *err = "could not allocate edited file";
        goto done;
    }
    memcpy(edited, s, found.start);
    memcpy(edited + found.start, text, new_len);
    memcpy(edited + found.start + new_len, s + found.end, len - found.end);
    if (asprintf(&output, "Edited %s: replaced %zu lines with %zu lines%s.", resolved,
                 line_count(s + found.start, found.end - found.start), line_count(text, new_len),
                 fuzzy ? " (fuzzy match — old_text did not exactly match file content)" : "") < 0) {
        output = NULL;
        *err = "could not allocate edit result";
        goto done;
    }
    if (tool_snapshot_save(snapshot, edited, kept + new_len, err) != 0) {
        free(output);
        output = NULL;
    } else {
        size_t line = 1;
        for (size_t i = 0; i < found.start; i++) line += s[i] == '\n';
        tool_file_diff_set(resolved, s + found.start, found.end - found.start, text, new_len, line, false);
    }

done:
    tool_snapshot_close(snapshot);
    free(search);
    free(edited);
    free(s);
    free(resolved);
    return output;
}
