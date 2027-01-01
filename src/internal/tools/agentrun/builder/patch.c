#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/tools/agentrun/builder/patch.h"
#include "internal/tools/agentrun/builder/copy.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/openat2.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

enum { CONTEXT = 3, HEADER_SIZE = 4 * PATH_MAX + 96 };

typedef struct { char *path; struct stat st; } Entry;
typedef struct { Entry *entries; size_t count, bytes, max_entries, max_bytes; int root; } Tree;
typedef struct { const char *p; size_t n; } Bytes;
typedef struct { char text[BUILD_PATCH_LIMIT + 1]; size_t n; } Diff;

static enum build_patch_status fail(struct build_patch *out, enum build_patch_status status,
                                 const char *message) {
    out->status = status;
    out->error = message;
    return status;
}

static int beneath(int root, const char *path, unsigned flags) {
    const struct open_how how = {
        .flags = flags | O_CLOEXEC,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV,
    };
    return (int)syscall(SYS_openat2, root, path, &how, sizeof how);
}

static bool identity(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static bool unchanged(const struct stat *a, const struct stat *b) {
    return identity(a, b) && a->st_mode == b->st_mode && a->st_nlink == b->st_nlink &&
           a->st_size == b->st_size && a->st_mtim.tv_sec == b->st_mtim.tv_sec &&
           a->st_mtim.tv_nsec == b->st_mtim.tv_nsec && a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
           a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool io_fail(struct build_patch *out) {
    fail(out, BUILD_PATCH_ERROR, "patch collection could not safely read the private snapshot or workspace");
    return false;
}

static bool unsupported(struct build_patch *out, const char *why) {
    fail(out, BUILD_PATCH_UNSUPPORTED, why);
    return false;
}

static bool oversize(struct build_patch *out) {
    fail(out, BUILD_PATCH_OVERFLOW, "patch collection exceeded a workspace or 8192-byte patch limit");
    return false;
}

/* Walk whole paths relative to the original fd; an intermediate descriptor
 * is for enumeration only. Refuse rather than silently omit new entries. */
static bool inventory(Tree *tree, char *path, size_t len, unsigned depth, struct build_patch *out) {
    int fd = beneath(tree->root, len ? path : ".", O_RDONLY | O_DIRECTORY);
    if (fd < 0) return io_fail(out);
    struct stat before, after;
    if (fstat(fd, &before) < 0) { close(fd); return io_fail(out); }
    DIR *dir = fdopendir(fd);
    if (!dir) { close(fd); return io_fail(out); }
    bool ok = true;
    while (ok) {
        errno = 0;
        struct dirent *de = readdir(dir);
        if (!de) { if (errno) ok = io_fail(out); break; }
        const char *name = de->d_name;
        if (!strcmp(name, ".") || !strcmp(name, "..")) continue;
        if (*name == '.') { ok = unsupported(out, "patch collection does not support hidden entries"); break; }
        size_t prefix = len + (len != 0), n = strlen(name);
        if (depth == BUILD_COPY_MAX_DEPTH || tree->count >= tree->max_entries || prefix + n >= PATH_MAX) {
            ok = oversize(out); break;
        }
        if (len) path[len] = '/';
        memcpy(path + prefix, name, n + 1);
        int child = beneath(tree->root, path, O_PATH);
        if (child < 0) {
            ok = (errno == ELOOP || errno == EXDEV)
                ? unsupported(out, "patch collection does not support links or mount crossings") : io_fail(out);
            break;
        }
        struct stat st;
        int ret = fstat(child, &st);
        close(child);
        if (ret < 0) { ok = io_fail(out); break; }
        bool subdir = S_ISDIR(st.st_mode);
        if ((st.st_mode & 07000) || (!subdir && (!S_ISREG(st.st_mode) || st.st_nlink != 1))) {
            ok = unsupported(out, "patch collection does not support privileged modes, special files, or hard links");
            break;
        }
        if (!subdir && (st.st_size < 0 || st.st_size > BUILD_COPY_MAX_FILE ||
                        (size_t)st.st_size > tree->max_bytes - tree->bytes)) {
            ok = oversize(out); break;
        }
        char *saved = strdup(path);
        if (!saved) { ok = io_fail(out); break; }
        tree->entries[tree->count++] = (Entry){saved, st};
        if (subdir) ok = inventory(tree, path, prefix + n, depth + 1, out);
        else tree->bytes += (size_t)st.st_size;
        path[len] = '\0';
    }
    if (ok && (fstat(fd, &after) < 0 || !unchanged(&before, &after))) ok = io_fail(out);
    closedir(dir);
    return ok;
}

static int by_path(const void *a, const void *b) {
    return strcmp(((const Entry *)a)->path, ((const Entry *)b)->path);
}

static void dispose_tree(Tree *tree) {
    for (size_t i = 0; i < tree->count; ++i) free(tree->entries[i].path);
    free(tree->entries);
}

static bool load(const Tree *tree, const Entry *entry, Bytes *data, struct build_patch *out) {
    /* Pin and check the type before opening for I/O, including when an
     * unexpected special file replaced the inventory entry. */
    int inode = beneath(tree->root, entry->path, O_PATH);
    if (inode < 0) return io_fail(out);
    struct stat st;
    if (fstat(inode, &st) < 0 || !unchanged(&entry->st, &st)) {
        close(inode); return io_fail(out);
    }
#ifdef __APPLE__
    int fd = term_mac_reopen(inode, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#else
    char name[64];
    snprintf(name, sizeof name, "/proc/self/fd/%d", inode);
    int fd = open(name, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#endif
    close(inode);
    if (fd < 0) return io_fail(out);
    size_t n = (size_t)entry->st.st_size;
    char *bytes = malloc(n + 1);
    bool ok = bytes && fstat(fd, &st) == 0 && unchanged(&entry->st, &st);
    for (size_t pos = 0; ok && pos < n;) {
        ssize_t got = read(fd, bytes + pos, n - pos);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) ok = false;
        else pos += (size_t)got;
    }
    if (ok) ok = fstat(fd, &st) == 0 && unchanged(&entry->st, &st);
    close(fd);
    if (!ok) { free(bytes); return io_fail(out); }
    bytes[n] = '\0';
    *data = (Bytes){bytes, n};
    return true;
}

static bool patch_path(const char *path) {
    for (const unsigned char *p = (const unsigned char *)path; *p; ++p) {
        unsigned char c = *p;
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
              c == '_' || c == '-' || c == '+' || c == '.' || c == '/')) return false;
    }
    return true;
}

static bool text_file(Bytes text) {
    /* Validate all changed text, including parts elided from the patch. Keep
     * control characters out of receipts; allow TAB, LF, and CRLF. */
    const unsigned char *p = (const unsigned char *)text.p;
    for (size_t i = 0; i < text.n;) {
        unsigned c = p[i++];
        if (c < 128) {
            if ((c < 32 && c != '\t' && c != '\n' && !(c == '\r' && i < text.n && p[i] == '\n')) ||
                c == 127) return false;
            continue;
        }
        unsigned more, min, value;
        if (c >= 0xc2 && c <= 0xdf) { more = 1; min = 0x80; value = c & 0x1f; }
        else if (c >= 0xe0 && c <= 0xef) { more = 2; min = 0x800; value = c & 0x0f; }
        else if (c >= 0xf0 && c <= 0xf4) { more = 3; min = 0x10000; value = c & 7; }
        else return false;
        if (more > text.n - i) return false;
        while (more--) {
            if ((p[i] & 0xc0) != 0x80) return false;
            value = (value << 6) | (p[i++] & 0x3f);
        }
        if (value < min || value < 0xa0 || value > 0x10ffff ||
            (value >= 0xd800 && value <= 0xdfff) || (value >= 0x202a && value <= 0x202e) ||
            (value >= 0x2066 && value <= 0x2069)) return false;
    }
    return true;
}

static bool equal(Bytes a, Bytes b) { return a.n == b.n && !memcmp(a.p, b.p, a.n); }

static size_t line_end(Bytes bytes, size_t pos) {
    const char *lf = memchr(bytes.p + pos, '\n', bytes.n - pos);
    return lf ? (size_t)(lf - bytes.p) + 1 : bytes.n;
}

static size_t line_start(Bytes bytes, size_t end) {
    const char *lf = end ? memrchr(bytes.p, '\n', end - 1) : NULL;
    return lf ? (size_t)(lf - bytes.p) + 1 : 0;
}

static size_t lines(Bytes bytes) {
    size_t count = 0;
    for (size_t pos = 0; pos < bytes.n; pos = line_end(bytes, pos)) ++count;
    return count;
}

static bool add(Diff *diff, const char *text, size_t n) {
    if (n > BUILD_PATCH_LIMIT - diff->n) return false;
    memcpy(diff->text + diff->n, text, n);
    diff->n += n;
    return true;
}

static const char no_eol[] = "\\ No newline at end of file\n";

static bool emit_lines(Diff *diff, char kind, Bytes bytes) {
    for (size_t pos = 0; pos < bytes.n;) {
        size_t end = line_end(bytes, pos);
        if (!add(diff, &kind, 1) || !add(diff, bytes.p + pos, end - pos)) return false;
        if (bytes.p[end - 1] != '\n' &&
            (!add(diff, "\n", 1) || !add(diff, no_eol, sizeof no_eol - 1))) return false;
        pos = end;
    }
    return true;
}

static int labels(char *buf, size_t cap, const char *path, bool fresh, bool empty) {
    if (fresh && empty)
        return snprintf(buf, cap, "diff --git a/%s b/%s\nnew file mode 100644\n", path, path);
    if (fresh)
        return snprintf(buf, cap, "diff --git a/%s b/%s\nnew file mode 100644\n--- /dev/null\n+++ b/%s\n",
                        path, path, path);
    return snprintf(buf, cap, "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n", path, path, path, path);
}

/* One exact hunk per changed file, eliding common prefix/suffix lines with
 * three lines of context. We fail closed if that bounded representation
 * cannot fit (e.g. edits a long way apart). */
static bool emit(Diff *diff, const char *path, bool fresh, Bytes old, Bytes new) {
    char header[HEADER_SIZE];
    int n = labels(header, sizeof header, path, fresh, !new.n);
    if (n < 0 || (size_t)n >= sizeof header || !add(diff, header, (size_t)n)) return false;
    if (fresh && !new.n) return true;
    size_t pre = 0, skip = 0;
    while (pre < old.n && pre < new.n) {
        size_t a = line_end(old, pre), b = line_end(new, pre);
        if (a != b || memcmp(old.p + pre, new.p + pre, a - pre)) break;
        pre = a;
        ++skip;
    }
    size_t left = pre;
    for (unsigned i = 0; i < CONTEXT && left; ++i) { left = line_start(old, left); --skip; }
    size_t a = old.n, b = new.n, suffix = 0;
    while (a > pre && b > pre) {
        size_t x = line_start(old, a), y = line_start(new, b);
        if (a - x != b - y || memcmp(old.p + x, new.p + y, a - x)) break;
        a = x;
        b = y;
        ++suffix;
    }
    size_t right = a;
    for (unsigned i = 0; i < CONTEXT && i < suffix; ++i) right = line_end(old, right);
    size_t na = lines((Bytes){old.p + left, right - left});
    size_t nb = lines((Bytes){new.p + left, b + (right - a) - left});
    n = snprintf(header, sizeof header, "@@ -%zu,%zu +%zu,%zu @@\n", skip + (na != 0), na,
                 skip + (nb != 0), nb);
    return n > 0 && (size_t)n < sizeof header && add(diff, header, (size_t)n) &&
           emit_lines(diff, ' ', (Bytes){old.p + left, pre - left}) &&
           emit_lines(diff, '-', (Bytes){old.p + pre, a - pre}) &&
           emit_lines(diff, '+', (Bytes){new.p + pre, b - pre}) &&
           emit_lines(diff, ' ', (Bytes){old.p + a, right - a});
}

static bool match(Bytes *input, const char *p, size_t n) {
    if (input->n < n || memcmp(input->p, p, n)) return false;
    input->p += n;
    input->n -= n;
    return true;
}

static bool number(Bytes *input, size_t *v) {
    *v = 0;
    size_t n = 0;
    while (n < input->n && input->p[n] >= '0' && input->p[n] <= '9') {
        *v = *v * 10 + (size_t)(input->p[n++] - '0');
        if (*v > BUILD_COPY_MAX_FILE) return false;
    }
    return n && match(input, input->p, n);
}

/* Interpret emitted patch bytes and check the reconstructed stream against
 * the final file. Prefix and suffix are copied from the baseline verbatim;
 * deletion and context lines must match it at exact numbered offsets. */
static bool replay(Bytes patch, const char *path, bool fresh, Bytes old, Bytes new) {
    char header[HEADER_SIZE];
    int len = labels(header, sizeof header, path, fresh, !new.n);
    if (len < 0 || (size_t)len >= sizeof header || !match(&patch, header, (size_t)len)) return false;
    if (fresh && !new.n) return !patch.n && !old.n;
    size_t a, na, b, nb;
    if (!match(&patch, "@@ -", 4) || !number(&patch, &a) || !match(&patch, ",", 1) ||
        !number(&patch, &na) || !match(&patch, " +", 2) || !number(&patch, &b) ||
        !match(&patch, ",", 1) || !number(&patch, &nb) || !match(&patch, " @@\n", 4) ||
        a < (na != 0) || b < (nb != 0) || a - (na != 0) != b - (nb != 0)) return false;
    for (size_t skip = a - (na != 0); skip; --skip) {
        const char *lf = memchr(old.p, '\n', old.n);
        if (!lf) return false;
        size_t n = (size_t)(lf - old.p) + 1;
        if (!match(&new, old.p, n) || !match(&old, old.p, n)) return false;
    }
    bool old_eol = true, new_eol = true, changed = false;
    while (patch.n) {
        char kind = *patch.p;
        if (!match(&patch, &kind, 1) || (kind != ' ' && kind != '-' && kind != '+')) return false;
        size_t end = line_end(patch, 0);
        if (!end || patch.p[end - 1] != '\n') return false;
        const char *body = patch.p;
        if (!match(&patch, body, end)) return false;
        bool eol = !match(&patch, no_eol, sizeof no_eol - 1);
        size_t n = end - !eol;
        if (!n) return false;
        if (kind != '+') {
            if (!na || !old_eol || !match(&old, body, n)) return false;
            --na;
            old_eol = eol;
        }
        if (kind != '-') {
            if (!nb || !new_eol || !match(&new, body, n)) return false;
            --nb;
            new_eol = eol;
        }
        changed |= kind != ' ';
    }
    return changed && !na && !nb && ((!old.n && !new.n) || (old_eol && new_eol && equal(old, new)));
}

/* A new directory is represented implicitly by at least one file below it. */
static bool has_file(const Tree *tree, size_t index) {
    const char *path = tree->entries[index].path;
    size_t n = strlen(path);
    for (size_t i = index + 1; i < tree->count; ++i) {
        const Entry *e = &tree->entries[i];
        if (strncmp(e->path, path, n)) break;
        if (e->path[n] == '/' && S_ISREG(e->st.st_mode)) return true;
    }
    return false;
}

static bool file_diff(const Tree *base, const Entry *orig, const Tree *work, const Entry *final,
                      Diff *diff, struct build_patch *out) {
    Bytes old = orig ? (Bytes){0} : (Bytes){"", 0}, new = {0};
    bool ok = (!orig || load(base, orig, &old, out)) && load(work, final, &new, out);
    if (ok && (!orig || !equal(old, new))) {
        size_t start = diff->n;
        if (!patch_path(final->path) || !text_file(old) || !text_file(new))
            ok = unsupported(out, "patch collection supports only safe ASCII paths and UTF-8 text changes");
        else if (!emit(diff, final->path, !orig, old, new)) ok = oversize(out);
        else if (!replay((Bytes){diff->text + start, diff->n - start}, final->path, !orig, old, new)) {
            fail(out, BUILD_PATCH_ERROR, "generated patch failed exact reconstruction");
            ok = false;
        } else ++out->changed_files;
    }
    if (orig) free((char *)old.p);
    free((char *)new.p);
    return ok;
}

static bool compare(Tree *base, Tree *work, Diff *diff, struct build_patch *out) {
    qsort(base->entries, base->count, sizeof *base->entries, by_path);
    qsort(work->entries, work->count, sizeof *work->entries, by_path);
    size_t a = 0;
    for (size_t b = 0; b < work->count; ++b) {
        const Entry *old = a < base->count ? &base->entries[a] : NULL;
        const Entry *new = &work->entries[b];
        int order = old ? strcmp(old->path, new->path) : 1;
        if (order < 0) return unsupported(out, "patch collection does not support deletions or renames");
        if (order == 0) {
            if (old->st.st_mode != new->st.st_mode)
                return unsupported(out, "patch collection does not support file type or mode changes");
            if (identity(&old->st, &new->st)) return io_fail(out);
            ++a;
        } else {
            old = NULL;
            if (S_ISDIR(new->st.st_mode)) {
                if ((new->st.st_mode & 0777) != 0755 || !has_file(work, b))
                    return unsupported(out, "new patch directories must be nonempty with mode 0755");
            } else if ((new->st.st_mode & 0777) != 0644) {
                return unsupported(out, "new patch files must have mode 0644");
            }
        }
        if (S_ISREG(new->st.st_mode) && !file_diff(base, old, work, new, diff, out)) return false;
    }
    return a == base->count || unsupported(out, "patch collection does not support deletions or renames");
}

enum build_patch_status build_patch_collect(int baseline_fd, int workspace_fd, struct build_patch *out) {
    *out = (struct build_patch){.status = BUILD_PATCH_ERROR};
    struct stat a, b;
    if (fstat(baseline_fd, &a) < 0 || fstat(workspace_fd, &b) < 0 ||
        !S_ISDIR(a.st_mode) || !S_ISDIR(b.st_mode) || identity(&a, &b)) {
        io_fail(out);
        return out->status;
    }
    if (a.st_mode != b.st_mode || (a.st_mode & 07000))
        return fail(out, BUILD_PATCH_UNSUPPORTED, "patch collection does not support workspace root mode changes");
    /* Only the edited tree can grow. Each added byte must fit in the diff,
     * and even a new empty file requires at least this much header space.
     * Builder writes only create files in existing directories. */
    const size_t min_header = sizeof("diff --git a/x b/x\nnew file mode 100644\n") - 1;
    Tree base = {.root = baseline_fd, .max_entries = BUILD_COPY_MAX_ENTRIES, .max_bytes = BUILD_COPY_MAX_BYTES};
    Tree work = {.root = workspace_fd, .max_entries = BUILD_COPY_MAX_ENTRIES + BUILD_PATCH_LIMIT / min_header,
                 .max_bytes = BUILD_COPY_MAX_BYTES + BUILD_PATCH_LIMIT};
    base.entries = calloc(base.max_entries, sizeof(Entry));
    work.entries = calloc(work.max_entries, sizeof(Entry));
    Diff diff = {0};
    char path[PATH_MAX] = "";
    if (!base.entries || !work.entries) io_fail(out);
    else if (inventory(&base, path, 0, 0, out) && inventory(&work, path, 0, 0, out) &&
             compare(&base, &work, &diff, out)) {
        if (!diff.n) out->status = BUILD_PATCH_EMPTY;
        else if ((out->text = strndup(diff.text, diff.n))) {
            out->size = diff.n;
            out->status = BUILD_PATCH_OK;
        } else io_fail(out);
    }
    if (out->status != BUILD_PATCH_OK) out->changed_files = 0;
    dispose_tree(&base);
    dispose_tree(&work);
    return out->status;
}

void build_patch_free(struct build_patch *patch) {
    free(patch->text);
    *patch = (struct build_patch){0};
}

json_t *build_patch_json(int baseline_fd, int workspace_fd) {
    struct build_patch patch;
    enum build_patch_status status = build_patch_collect(baseline_fd, workspace_fd, &patch);
    json_t *result = json_pack("{s:s,s:s,s:i,s:s}",
        "status", status == BUILD_PATCH_OK ? "verified" : status == BUILD_PATCH_EMPTY ? "empty" : "error",
        "text", patch.text ? patch.text : "", "changed_files", (int)patch.changed_files,
        "error", patch.error ? patch.error : "");
    build_patch_free(&patch);
    return result;
}
