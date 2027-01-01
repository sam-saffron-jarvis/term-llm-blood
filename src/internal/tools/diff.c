#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/tools/local_tools.h"
#include <stdlib.h>
#include <string.h>

#define DIFF_LIMIT (1024u * 1024u)
#define FILE_LIMIT (4u * 1024u * 1024u)
#define SEARCH_LIMIT (64u * 1024u * 1024u)
#define LABEL_LIMIT 4096u

typedef struct { const char *p; size_t n; } Span;
typedef struct { char *p; size_t n; } Buffer;
typedef struct { size_t before, count; } Range;

static Span take_line(Span *in) {
    const char *lf = memchr(in->p, '\n', in->n);
    Span line = {in->p, lf ? (size_t)(lf - in->p) : in->n};
    size_t used = line.n + (lf != NULL);
    in->p += used;
    in->n -= used;
    return line;
}

static bool prefix(Span s, const char *text) {
    size_t n = strlen(text);
    return s.n >= n && !memcmp(s.p, text, n);
}

static bool same(Span a, Span b) {
    return a.n == b.n && !memcmp(a.p, b.p, a.n);
}

static Span drop(Span s, size_t n) { return (Span){s.p + n, s.n - n}; }

static Span metadata(Span s) {
    if (s.n && s.p[s.n - 1] == '\r') s.n--;
    return s;
}

static Span header_path(Span line, const char *marker, bool exact) {
    if (!prefix(line, marker)) return (Span){"", 0};
    line = drop(metadata(line), 4);
    if (!exact) {
        const char *tab = memchr(line.p, '\t', line.n);
        if (tab) line.n = (size_t)(tab - line.p);
    }
    return line;
}

static bool literal_name(Span path) {
    if (!path.n || path.n > LABEL_LIMIT || same(path, (Span){"/dev/null", 9})) return false;
    for (size_t i = 0; i < path.n; i++) {
        unsigned char c = path.p[i];
        if (c < 32 || c == 127) return false;
    }
    return true;
}

static bool safe_name(Span path) {
    if (!literal_name(path) || path.p[0] == '"') return false;
    for (size_t i = 0; i < path.n; i++) {
        if ((i == 0 || path.p[i - 1] == '/') && path.p[i] == '.' &&
            i + 1 < path.n && path.p[i + 1] == '.' &&
            (i + 2 == path.n || path.p[i + 2] == '/')) return false;
    }
    return true;
}

static bool hex_digit(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
}

static bool git_index(Span s) {
    s = drop(metadata(s), 6);  /* index OLD..NEW [MODE] */
    size_t a = 0, b = 0;
    while (a < s.n && hex_digit(s.p[a])) a++;
    if (!a || a > 64 || !prefix(drop(s, a), "..")) return false;
    s = drop(s, a + 2);
    while (b < s.n && hex_digit(s.p[b])) b++;
    if (!b || b > 64) return false;
    s = drop(s, b);
    return !s.n || same(s, (Span){" 100644", 7}) || same(s, (Span){" 100755", 7});
}

/* A non-NULL label selects the CLI's literal raw-patch protocol. Only the
 * local tool (label.p == NULL) may derive an I/O path from the header. */
static bool file_header(Span *patch, Span label, Span *path) {
    bool exact = label.p != NULL;
    Span a = take_line(patch), git = {NULL, 0};
    if (!exact && prefix(a, "diff --git ")) {
        git = drop(metadata(a), 11);
        a = take_line(patch);
        if (prefix(a, "index ")) {
            if (!git_index(a)) return false;
            a = take_line(patch);
        }
    }
    a = header_path(a, "--- ", exact);
    Span b = header_path(take_line(patch), "+++ ", exact);
    bool git_paths = prefix(a, "a/") && prefix(b, "b/") && same(drop(a, 2), drop(b, 2));
    if (exact) {
        if (!literal_name(label)) return false;
        if (git_paths) return label.p[0] != '/' && same(label, drop(a, 2));
        return same(label, a) && same(label, b);
    }
    if (!safe_name(a) || !safe_name(b)) return false;
    if (git.p && (!git_paths || git.n != a.n + b.n + 1 || git.p[a.n] != ' ' ||
                  !same((Span){git.p, a.n}, a) || !same(drop(git, a.n + 1), b))) return false;
    if (!git_paths && !same(a, b)) return false;
    *path = git_paths ? drop(a, 2) : a;
    return safe_name(*path) && (!git_paths || path->p[0] != '/');
}

static bool number(Span *s, size_t *n) {
    size_t i = 0, v = 0;
    while (i < s->n && s->p[i] >= '0' && s->p[i] <= '9') {
        v = v * 10 + (size_t)(s->p[i++] - '0');
        if (v > FILE_LIMIT) return false;
    }
    if (!i) return false;
    *s = drop(*s, i);
    *n = v;
    return true;
}

static bool range(Span *s, Range *r) {
    size_t start, count = 1;
    if (!number(s, &start)) return false;
    if (prefix(*s, ",")) {
        *s = drop(*s, 1);
        if (!number(s, &count)) return false;
    }
    if (!start && count) return false;
    *r = (Range){start - (count != 0), count};
    return true;
}

static bool parse_header(Span s, bool *numbered, Range *old, Range *new) {
    s = metadata(s);
    if (same(s, (Span){"@@", 2})) {
        *numbered = false;
        return true;
    }
    if (!prefix(s, "@@ ")) return false;
    s = drop(s, 3);
    *numbered = prefix(s, "-");
    if (!*numbered) return s.n > 3 && !memcmp(s.p + s.n - 3, " @@", 3);
    s = drop(s, 1);
    if (!range(&s, old) || !prefix(s, " +")) return false;
    s = drop(s, 2);
    return range(&s, new) && prefix(s, " @@") && (s.n == 3 || s.p[3] == ' ');
}

static bool append(Buffer *b, size_t limit, Span text, bool lf) {
    if (text.n + lf > limit - b->n) return false;
    memcpy(b->p + b->n, text.p, text.n);
    b->n += text.n;
    if (lf) b->p[b->n++] = '\n';
    return true;
}

static bool ends_lf(Buffer b) { return !b.n || b.p[b.n - 1] == '\n'; }

static bool hunk_body(Span *patch, size_t limit, bool numbered, Buffer *old, Buffer *new,
                      size_t *old_count, size_t *new_count) {
    const Span marker = {"\\ No newline at end of file", sizeof("\\ No newline at end of file") - 1};
    *old_count = *new_count = 0;
    bool changed = false;
    while (patch->n && !prefix(*patch, "@@")) {
        Span line = take_line(patch);
        if (!line.n) return false;
        char kind = line.p[0];
        if (kind != ' ' && kind != '-' && kind != '+') return false;
        if (!numbered && prefix(line, "--- ") && prefix(*patch, "+++ ")) return false;
        if (!numbered && same(metadata(line), (Span){"-...", 4})) return false;
        Span next = *patch;
        bool lf = !same(metadata(take_line(&next)), marker);
        if (!lf) *patch = next;
        Span body = drop(line, 1);
        /* An empty unterminated line is not a line. */
        if (!lf && !body.n) return false;
        if (kind != '+') {
            if (!ends_lf(*old) || !append(old, limit, body, lf)) return false;
            ++*old_count;
        }
        if (kind != '-') {
            if (!ends_lf(*new) || !append(new, limit, body, lf)) return false;
            ++*new_count;
        }
        changed |= kind != ' ';
    }
    return changed;
}

/* Match only at line boundaries. The caller prefixes needle with LF so even
 * repeated sub-line matches cannot force repeated scans of the input. */
static const char *unique_match(Span rest, Buffer old) {
    if (!old.n || old.n > rest.n) return NULL;
    if (!ends_lf(old)) {
        const char *p = rest.p + rest.n - old.n;
        return (p == rest.p || p[-1] == '\n') && !memcmp(p, old.p, old.n) ? p : NULL;
    }
    const char *first = !memcmp(rest.p, old.p, old.n) ? rest.p : NULL;
    const char *match = memmem(rest.p, rest.n, old.p - 1, old.n + 1);
    if (!match) return first;
    if (first) return NULL;
    size_t off = (size_t)(match + 1 - rest.p);
    return memmem(match + 1, rest.n - off, old.p - 1, old.n + 1) ? NULL : match + 1;
}

static bool apply_diff(Span patch, Span source, Buffer *out, size_t limit, char *before, char *after,
                       bool exact) {
    size_t off = 0, old_lines = 0, new_lines = 0, hunks = 0;
    size_t budget = SEARCH_LIMIT;
    while (patch.n) {
        bool numbered;
        Range from, to;
        if (!parse_header(take_line(&patch), &numbered, &from, &to) || (exact && !numbered)) return false;
        Buffer old = {before + 1, 0}, new = {after, 0};
        size_t consumed, produced, start = off, skipped = 0;
        if (!hunk_body(&patch, limit, numbered, &old, &new, &consumed, &produced)) return false;
        if (off && source.p[off - 1] != '\n') return false;
        if (numbered) {
            if (from.before < old_lines || consumed != from.count || produced != to.count) return false;
            while (old_lines + skipped < from.before && start < source.n) {
                const char *lf = memchr(source.p + start, '\n', source.n - start);
                if (!lf) return false;
                start = (size_t)(lf + 1 - source.p);
                skipped++;
            }
            if (old_lines + skipped != from.before || new_lines + skipped != to.before ||
                old.n > source.n - start || memcmp(source.p + start, old.p, old.n) ||
                (!ends_lf(old) && old.n != source.n - start)) return false;
        } else {
            Span rest = drop(source, off);
            /* At most two searches of the remaining source per named hunk. */
            if (rest.n * 2 > budget) return false;
            budget -= rest.n * 2;
            const char *found = unique_match(rest, old);
            if (!found) return false;
            start = (size_t)(found - source.p);
            for (size_t i = off; i < start; i++) skipped += source.p[i] == '\n';
        }
        if ((!ends_lf(*out) && (start != off || new.n)) ||
            !append(out, FILE_LIMIT, (Span){source.p + off, start - off}, false) ||
            !append(out, FILE_LIMIT, (Span){new.p, new.n}, false)) return false;
        off = start + old.n;
        old_lines += skipped + consumed;
        new_lines += skipped + produced;
        hunks++;
    }
    return hunks && (off == source.n || ends_lf(*out)) &&
        append(out, FILE_LIMIT, drop(source, off), false);
}

static bool diff_text(const char *diff, size_t n, const char **err) {
    *err = "Expected a nonempty text diff of at most 1 MiB";
    return diff && n && n <= DIFF_LIMIT && !memchr(diff, 0, n);
}

static char *diff_result(Span patch, Span source, size_t patch_n, bool exact, size_t *out_n,
                         const char **err) {
    *err = "Unified diff requires a text file";
    if (!source.p || source.n > FILE_LIMIT || memchr(source.p, 0, source.n)) return NULL;

    *err = "Out of memory";
    char *old = malloc(patch_n + 1), *new = malloc(patch_n), *result = NULL;
    Buffer out = {malloc(FILE_LIMIT + 1), 0};
    if (!old || !new || !out.p) goto done;
    old[0] = '\n';
    *err = "Invalid unified diff or hunks did not exactly match an unchanged, ordered location";
    if (!apply_diff(patch, source, &out, patch_n, old, new, exact)) goto done;
    if (source.n && !out.n) {
        *err = "Unified diff may not empty an existing file";
        goto done;
    }
    out.p[out.n] = '\0';
    *out_n = out.n;
    *err = NULL;
    result = out.p;
    out.p = NULL;
 done:
    free(out.p);
    free(new);
    free(old);
    return result;
}

char *tool_diff_preview(const char *label, const char *src, size_t n, const char *diff,
                      size_t patch_n, size_t *out_n, const char **err) {
    *out_n = 0;
    if (!diff_text(diff, patch_n, err)) return NULL;
    Span patch = {diff, patch_n};
    *err = "Expected one unified diff with headers matching the selected file label; no creation, deletion, or rename";
    if (!label || !file_header(&patch, (Span){label, strnlen(label, LABEL_LIMIT + 1)}, NULL)) return NULL;
    return diff_result(patch, (Span){src, n}, patch_n, true, out_n, err);
}

TOOL_HANDLER(unified_diff) {
    json_t *value = json_object_get(args, "diff");
    const char *diff = json_string_value(value);
    size_t n = json_string_length(value);
    if (!diff_text(diff, n, err) || json_object_size(args) != 1) return NULL;
    Span patch = {diff, n}, name;
    *err = "Expected one existing file with matching unified diff paths; no creation, deletion, or rename";
    if (!file_header(&patch, (Span){NULL, 0}, &name)) return NULL;

    char *result = NULL, *ready = NULL, *input = NULL, *path = NULL, *out = NULL;
    char *raw = strndup(name.p, name.n);
    size_t bytes = 0, out_n = 0;
    *err = "Out of memory";
    if (!raw) goto done;
    path = tool_path(raw, true, false, err);
    if (!path || !(input = tool_load(path, FILE_LIMIT, &bytes, err))) goto done;
    out = diff_result(patch, (Span){input, bytes}, n, false, &out_n, err);
    if (!out) goto done;

    bool changed = bytes != out_n || memcmp(input, out, bytes);
    *err = "Out of memory";
    ready = strdup(changed ? "Applied unified diff." : "No changes to apply.");
    if (!ready || (changed && tool_save(path, out, out_n, err))) goto done;
    result = ready;
    ready = NULL;
    *err = NULL;
 done:
    free(ready);
    free(out);
    free(input);
    free(path);
    free(raw);
    return result;
}
