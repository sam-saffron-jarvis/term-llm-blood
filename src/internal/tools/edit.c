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
struct anchor { const char *text; size_t len, pos; };
struct line { size_t start, body_end, next, left, right; };
enum match { NONE, UNIQUE, AMBIGUOUS, TOO_COMPLEX, INVALID };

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
                              size_t n, struct span *found, bool whole_lines)
{
    const char *p = find_bytes(s, 0, len, old, n);
    if (!p) return NONE;
    if (!whole_lines) {
        size_t start = (size_t)(p - s);
        // Count overlapping occurrences too.
        if (find_bytes(s, start + 1, len, old, n)) return AMBIGUOUS;
        *found = (struct span){start, start + n};
        return UNIQUE;
    }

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

static enum match elided_match(const char *s, size_t len, const char *old,
                               struct span *found)
{
    struct anchor anchors[ANCHOR_LIMIT];
    size_t count = 0;
    for (const char *p = old;;) {
        const char *marker = strstr(p, MARKER);
        size_t n = marker ? (size_t)(marker - p) : strlen(p);
        // Require literal anchors on both sides of every wildcard.
        if (!n) return INVALID;
        if (count == ANCHOR_LIMIT) return TOO_COMPLEX;
        anchors[count++] = (struct anchor){p, n, 0};
        if (!marker) break;
        p = marker + sizeof(MARKER) - 1;
    }

    // Earliest placements always leave maximal space for later anchors.
    size_t end = 0;
    for (size_t i = 0; i < count; i++) {
        struct anchor *a = &anchors[i];
        const char *p = find_bytes(s, end, len, a->text, a->len);
        if (!p) return NONE;
        a->pos = (size_t)(p - s);
        end = a->pos + a->len;
    }

    // If any alternative chain exists, its rightmost changed anchor can
    // move later while still fitting before the original next anchor.
    for (size_t i = 0; i < count; i++) {
        const struct anchor *a = &anchors[i];
        size_t limit = i + 1 < count ? anchors[i + 1].pos : len;
        if (find_bytes(s, a->pos + 1, limit, a->text, a->len))
            return AMBIGUOUS;
    }
    *found = (struct span){anchors[0].pos, end};
    return UNIQUE;
}

static bool horizontal(char c)
{
    return c == ' ' || c == '\t';
}

static size_t indentation(const char *s, size_t n)
{
    size_t i = 0;
    while (i < n && horizontal(s[i])) i++;
    return i;
}

static struct line *split_lines(const char *s, size_t len, size_t *count)
{
    size_t n = len != 0;
    for (size_t i = 0; i + 1 < len; i++) {
        if (s[i] == '\n' && ++n > LINE_LIMIT) return NULL;
    }
    struct line *lines = malloc((n ? n : 1) * sizeof(*lines));
    if (!lines) return NULL;
    for (size_t i = 0, start = 0; i < n; i++) {
        const char *nl = memchr(s + start, '\n', len - start);
        size_t end = nl ? (size_t)(nl - s) : len;
        size_t next = end + (nl != NULL);
        if (nl && end > start && s[end - 1] == '\r') end--;
        size_t left = start + indentation(s + start, end - start);
        size_t right = end;
        while (right > left && horizontal(s[right - 1])) right--;
        lines[i] = (struct line){start, end, next, left, right};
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

static enum match context_match(const char *s, const struct line *lines, size_t n,
                                const char *old, const struct line *pattern, size_t m,
                                bool terminated, struct span *found, size_t *budget)
{
    if (!m || m > n) return NONE;
    enum match result = NONE;
    for (size_t i = 0; i <= n - m; i++) {
        size_t j = 0;
        const struct line *tail = &lines[i + m - 1];
        if (terminated && tail->next == tail->body_end) continue;
        for (; j < m; j++) {
            const struct line *a = &lines[i + j], *b = &pattern[j];
            size_t size = a->right - a->left;
            if (!*budget) return TOO_COMPLEX;
            --*budget;
            if (size != b->right - b->left) break;
            if (size > *budget) return TOO_COMPLEX;
            *budget -= size;
            if (memcmp(s + a->left, old + b->left, size)) break;
        }
        if (j != m) continue;
        if (result == UNIQUE) return AMBIGUOUS;
        *found = (struct span){lines[i].start, terminated ? tail->next : tail->body_end};
        result = UNIQUE;
    }
    return result;
}

static enum match normalized_match(const char *s, size_t len, const char *old,
                                   size_t n, struct span *found, size_t *old_indent,
                                   const char **indent_source)
{
    size_t count, m, budget = COMPARE_LIMIT;
    struct line *lines = split_lines(s, len, &count);
    struct line *pattern = split_lines(old, n, &m);
    enum match result = TOO_COMPLEX;
    if (lines && pattern) {
        bool terminated = old[n - 1] == '\n';
        result = context_match(s, lines, count, old, pattern, m, terminated, found, &budget);
        if (result == NONE) {
            count = discard_blanks(lines, count);
            m = discard_blanks(pattern, m);
            result = context_match(s, lines, count, old, pattern, m, terminated, found, &budget);
        }
        if (result == UNIQUE) {
            *old_indent = pattern[0].left - pattern[0].start;
            *indent_source = old + pattern[0].start;
        }
    }
    free(lines);
    free(pattern);
    return result;
}

// Rebase replacement lines that retain the input snippet's base indent.
// Passing NULL base copies the replacement verbatim.
static bool replacement(char *out, const char *text, size_t n, const char *old,
                        size_t old_indent, const char *base, size_t base_len,
                        size_t limit, size_t *written)
{
    size_t used = 0;
    if (!base) {
        if (n > limit) return false;
        if (out) memcpy(out, text, n);
        *written = n;
        return true;
    }
    for (size_t start = 0; start < n;) {
        const char *nl = memchr(text + start, '\n', n - start);
        size_t end = nl ? (size_t)(nl - text) + 1 : n;
        size_t body = nl ? end - 1 : end;
        if (nl && body > start && text[body - 1] == '\r') body--;
        size_t lead = indentation(text + start, body - start);
        if (lead < body - start && lead >= old_indent &&
            !memcmp(text + start, old, old_indent)) {
            if (base_len > limit - used) return false;
            if (out) memcpy(out + used, base, base_len);
            used += base_len;
            start += old_indent;
        }
        if (end - start > limit - used) return false;
        if (out) memcpy(out + used, text + start, end - start);
        used += end - start;
        start = end;
    }
    *written = used;
    return true;
}

char *lt_edit_exact(const char *src, size_t n, const char *old, size_t old_n,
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
    enum match status = exact_match(src, n, old, old_n, &found, true);
    if (status != UNIQUE) {
        *err = status == AMBIGUOUS ? "SEARCH matches multiple complete blocks; add unique context" :
               status == TOO_COMPLEX ? "SEARCH match is too complex" :
               "SEARCH was not found as a complete line or block";
        return NULL;
    }

    // For replacement leave the original LF/CRLF (if any) in the suffix.
    // Deletion consumes it with the matched lines.
    size_t end = text_n ? found.start + old_n : found.end;
    size_t kept = n - (end - found.start), body = 0;
    if (!replacement(NULL, text, text_n, old, 0, NULL, 0, EXACT_LIMIT - kept, &body)) {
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

LT_TOOL(edit_file)
{
    const char *path = lt_str(args, "path");
    const char *old = lt_str(args, "old_text");
    const char *text = lt_str(args, "new_text");
    size_t n = json_string_length(json_object_get(args, "old_text"));
    size_t new_len = json_string_length(json_object_get(args, "new_text"));
    if (!path || !*path || !old || !n || !text ||
        strlen(path) != json_string_length(json_object_get(args, "path")) ||
        memchr(old, 0, n) || memchr(text, 0, new_len)) {
        *err = "edit_file requires a path, nonempty old_text and new_text";
        return NULL;
    }
    if (n > SEARCH_LIMIT || new_len > EDIT_LIMIT) {
        *err = "edit_file input is too large";
        return NULL;
    }

    char *resolved = lt_path(path, true, false, err);
    if (!resolved) return NULL;
    size_t len;
    char *s = lt_load(resolved, EDIT_LIMIT, &len, err);
    char *output = NULL, *edited = NULL;
    if (!s) goto done;
    if (memchr(s, 0, len)) {
        *err = "edit_file does not edit binary files";
        goto done;
    }

    struct span found;
    const char *base = NULL, *indent_source = old;
    size_t base_len = 0, old_indent = 0;
    bool wildcard = strstr(old, MARKER) != NULL, normalized = false;
    enum match status = wildcard ? elided_match(s, len, old, &found)
                                 : exact_match(s, len, old, n, &found, false);
    if (status == NONE && !wildcard) {
        status = normalized_match(s, len, old, n, &found, &old_indent, &indent_source);
        normalized = status == UNIQUE;
    }
    if (status != UNIQUE) {
        *err = status == AMBIGUOUS ? "old_text is ambiguous; add unique context" :
               status == TOO_COMPLEX ? "edit_file match is too complex" :
               status == INVALID ? "elision requires nonempty literal anchors" :
               "old_text was not found";
        goto done;
    }
    if (normalized) {
        base = s + found.start;
        base_len = indentation(base, found.end - found.start);
    }
    size_t kept = len - (found.end - found.start), body = 0;
    if (!replacement(NULL, text, new_len, indent_source, old_indent, base, base_len,
                     EDIT_LIMIT - kept, &body)) {
        *err = "edited file would exceed size limit";
        goto done;
    }
    edited = malloc(kept + body + 1);
    if (!edited) {
        *err = "could not allocate edited file";
        goto done;
    }
    memcpy(edited, s, found.start);
    if (!replacement(edited + found.start, text, new_len, indent_source, old_indent,
                     base, base_len, body, &body)) {
        *err = "could not assemble edited file";
        goto done;
    }
    memcpy(edited + found.start + body, s + found.end, len - found.end);
    if (asprintf(&output, "Edited file: replaced %zu lines with %zu lines%s.",
                 line_count(s + found.start, found.end - found.start),
                 line_count(edited + found.start, body),
                 normalized ? " (context match)" : wildcard ? " (elided match)" : "") < 0) {
        output = NULL;
        *err = "could not allocate edit result";
        goto done;
    }
    if ((kept + body != len || memcmp(edited, s, len)) &&
        lt_save(resolved, edited, kept + body, err) != 0) {
        free(output);
        output = NULL;
    }

done:
    free(edited);
    free(s);
    free(resolved);
    return output;
}
