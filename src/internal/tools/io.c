#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/tools/local_tools.h"
#include "internal/tools/workspace/read.h"
#include "internal/codemode/code.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#ifdef __APPLE__
#include <sys/acl.h>
#else
#include <sys/xattr.h>
#endif
#include <unistd.h>

// Walk the validated absolute path without following any component, even if
// the filesystem changed since validation. Keep the parent pinned for I/O.
static int tool_io_parent(char *path, bool create, const char **name) {
    const int flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    if (path[0] != '/') return -1;
    int dir = open("/", flags);
    if (dir < 0) return -1;
    char *part = path + 1;
    for (;;) {
        if (!create && cm_local_stop()) break;
        char *slash = strchr(part, '/');
        if (slash) *slash = '\0';
        if (!*part || strcmp(part, ".") == 0 || strcmp(part, "..") == 0) {
            if (slash) *slash = '/';
            break;
        }
        if (!slash) {
            *name = part;
            return dir;
        }
        int next = openat(dir, part, flags);
        if (next < 0 && errno == ENOENT && create &&
            (mkdirat(dir, part, 0755) == 0 || errno == EEXIST)) {
            next = openat(dir, part, flags);
        }
        *slash = '/';
        close(dir);
        if (next < 0) return -1;
        dir = next;
        part = slash + 1;
    }
    close(dir);
    return -1;
}

// Called only with a path already authorized by tool_path(..., true, true).
// Do not classify unsafe, inaccessible or invalid targets as missing.
bool tool_edit_missing(const char *absolute) {
    char *path = strdup(absolute);
    if (!path) return false;
    const char *name;
    int dir = tool_io_parent(path, false, &name);
    bool missing = false;
    if (dir >= 0) {
        struct stat info;
        missing = fstatat(dir, name, &info, AT_SYMLINK_NOFOLLOW) < 0 && errno == ENOENT;
        close(dir);
    }
    free(path);
    return missing;
}

static ssize_t tool_io_read(int fd, char *buf, size_t count) {
    ssize_t n;
    do {
        if (cm_local_stop()) return -1;
        n = read(fd, buf, count);
    } while (n < 0 && errno == EINTR);
    return n;
}

static int tool_io_open_parent_read(const char *path, const char **err) {
    char *absolute = tool_path(path, false, false, err);
    if (!absolute) return -1;
    const char *name;
    int dir = tool_io_parent(absolute, false, &name);
    int fd = -1;
    struct stat st;
    if (dir >= 0) {
        if (!cm_local_stop() &&
            fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISREG(st.st_mode) &&
            !cm_local_stop())
            fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
        close(dir);
    }
    free(absolute);
    if (fd < 0) *err = cm_local_stop() ? "read interrupted" : "could not read regular file";
    return fd;
}

// Read an already-open descriptor; the caller retains ownership of the fd.
char *workspace_read_fd(int fd, size_t limit, size_t *len, const char **err) {
    struct stat st;
    char *buf = NULL;
    const char *failure = "could not read regular file";
    if (cm_local_stop() || fstat(fd, &st) < 0 || !S_ISREG(st.st_mode)) goto fail;

    if (limit == SIZE_MAX) --limit; // Reserve one byte for the extra NUL.
    if (st.st_size > 0 && (uintmax_t)st.st_size > limit) goto too_large;
    size_t used = 0, capacity = limit < 8192 ? limit : 8192;
    buf = malloc(capacity + 1);
    if (!buf) goto fail;
    for (;;) {
        if (used == capacity) {
            // EOF at the limit succeeds; a file which grew past it does not.
            char byte;
            ssize_t n = tool_io_read(fd, &byte, 1);
            if (n < 0) goto fail;
            if (n == 0) break;
            if (used == limit) goto too_large;
            capacity += capacity > limit - capacity ? limit - capacity : capacity;
            char *larger = realloc(buf, capacity + 1);
            if (!larger) goto fail;
            buf = larger;
            buf[used++] = byte;
        }
        size_t chunk = capacity - used;
        if (chunk > 8192) chunk = 8192;
        if (chunk == 0) continue;
        ssize_t n = tool_io_read(fd, buf + used, chunk);
        if (n < 0) goto fail;
        if (n == 0) break;
        used += (size_t)n;
    }
    if (cm_local_stop()) goto fail;
    buf[used] = '\0';
    if (len) *len = used;
    return buf;

too_large:
    failure = "file exceeds read limit";
fail:
    free(buf);
    *err = cm_local_stop() ? "read interrupted" : failure;
    return NULL;
}

char *tool_load(const char *path, size_t limit, size_t *len, const char **err) {
    if (len) *len = 0;
    if (cm_local_stop()) {
        *err = "read interrupted";
        return NULL;
    }
    int fd;
    switch (tool_child_mode()) {
    case 0:
        fd = tool_io_open_parent_read(path, err);
        break;
    case 2: {
        // Launch binds this canonical path to the inherited directory fd.
        // Do not derive the name from the child's current working directory.
        const char *root = getenv("TERM_LLM_CHILD_ROOT");
        if (!root || !*root) {
            *err = "invalid child read scope";
            return NULL;
        }
        fd = tool_child_open_read(4, root, path, err);
        break;
    }
    default:
        *err = "file reads are unavailable in this child context";
        return NULL;
    }
    if (fd < 0) return NULL;
    char *buf = workspace_read_fd(fd, limit, len, err);
    close(fd);
    return buf;
}

// 0 = absent, 1 = safe existing regular file, -1 = error or unsafe type/link.
static int tool_io_destination(int dir, const char *name, struct stat *st) {
    if (fstatat(dir, name, st, AT_SYMLINK_NOFOLLOW) < 0) return errno == ENOENT ? 0 : -1;
    return S_ISREG(st->st_mode) && st->st_nlink == 1 ? 1 : -1;
}

static bool tool_io_same(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static int tool_io_temp(int dir, const char *name, char tmp[37], int access) {
    static const char hex[] = "0123456789abcdef";
    memcpy(tmp, ".lt-", 4);
    tmp[36] = '\0';
    for (unsigned tries = 0; tries < 32; ++tries) {
        unsigned char random[16];
        if (getentropy(random, sizeof(random)) < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        for (size_t i = 0; i < sizeof(random); ++i) {
            tmp[4 + 2 * i] = hex[random[i] >> 4];
            tmp[5 + 2 * i] = hex[random[i] & 15];
        }
        if (strcmp(tmp, name) == 0) continue;
        int fd = openat(dir, tmp, access | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd >= 0 || errno != EEXIST) return fd;
    }
    return -1;
}

static int tool_io_write(int fd, const char *bytes, size_t len) {
    while (len) {
        size_t chunk = len > (size_t)SSIZE_MAX ? (size_t)SSIZE_MAX : len;
        ssize_t n = write(fd, bytes, chunk);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        bytes += (size_t)n;
        len -= (size_t)n;
    }
    return 0;
}

static int tool_io_sync(int fd) {
    int result;
    do {
        result = fsync(fd);
    } while (result < 0 && errno == EINTR);
    return result;
}

// Prepare the same-directory temp without modifying the destination. On
// success the caller owns its name; on failure the helper removes it.
static int tool_io_prepare(int dir, const char *name, const char *bytes, size_t len,
                         mode_t mode, char tmp[37], struct stat *temp) {
    int fd = tool_io_temp(dir, name, tmp, O_WRONLY);
    if (fd < 0) return -1;

    // Do not propagate setuid/setgid/sticky bits from old files.
    int ready = tool_io_write(fd, bytes, len);
    if (ready == 0) ready = fchmod(fd, mode & 0777);
    if (ready == 0) ready = tool_io_sync(fd);
    if (ready == 0) ready = fstat(fd, temp);
    if (close(fd) < 0) ready = -1;
    if (ready < 0) unlinkat(dir, tmp, 0);
    return ready;
}

static _Thread_local char *tool_pending_file_diff;

char *tool_file_diff_take(void) {
    char *result = tool_pending_file_diff;
    tool_pending_file_diff = NULL;
    return result;
}

void tool_file_diff_set(const char *path, const char *before, size_t before_n,
                        const char *after, size_t after_n, size_t line, bool created) {
    if (before_n >= TOOL_FILE_DIFF_LIMIT || after_n >= TOOL_FILE_DIFF_LIMIT) return;
    json_t *meta = json_pack("{s:s,s:s%,s:s%,s:I,s:s}", "file", path, "old", before, before_n,
                             "new", after, after_n, "line", (json_int_t)line,
                             "operation", created ? "create" : "");
    if (!meta) return;
    free(tool_pending_file_diff);
    tool_pending_file_diff = json_dumps(meta, JSON_COMPACT);
    json_decref(meta);
}

typedef struct {
    size_t lines;
    bool trailing_line;
} ToolLineCount;

static void tool_count_lines(ToolLineCount *count, const char *bytes, size_t len) {
    for (size_t i = 0; i < len; i++) count->lines += bytes[i] == '\n';
    if (len) count->trailing_line = bytes[len - 1] != '\n';
}

static bool tool_io_count_original(int dir, const char *name, const struct stat *original,
                                  ToolLineCount *count, char *before, size_t *before_n) {
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat opened;
    bool ok = fstat(fd, &opened) == 0 && S_ISREG(opened.st_mode) && opened.st_nlink == 1 &&
              tool_io_same(original, &opened);
    char chunk[8192];
    ssize_t n = 0;
    while (ok && (n = tool_io_read(fd, chunk, sizeof(chunk))) > 0) {
        tool_count_lines(count, chunk, (size_t)n);
        if (before && *before_n < TOOL_FILE_DIFF_LIMIT) {
            if ((size_t)n >= TOOL_FILE_DIFF_LIMIT - *before_n) *before_n = TOOL_FILE_DIFF_LIMIT;
            else {
                memcpy(before + *before_n, chunk, (size_t)n);
                *before_n += (size_t)n;
            }
        }
    }
    close(fd);
    return ok && n == 0;
}

static int tool_save_file(const char *path, const char *bytes, size_t len,
                          char **receipt, const char **err) {
    if (len && !bytes) {
        *err = "missing file contents";
        return -1;
    }
    char *absolute = tool_path(path, true, true, err);
    if (!absolute) return -1;
    char before_text[TOOL_FILE_DIFF_LIMIT];
    size_t before_n = 0;
    const char *name;
    int dir = tool_io_parent(absolute, true, &name);
    int result = -1;
    *err = "could not save regular file";
    if (dir < 0) goto done;
    struct stat original, current, temp;
    int existing = tool_io_destination(dir, name, &original);
    if (existing < 0) goto done;
    if (receipt) {
        ToolLineCount before = {0}, after = {0};
        if (existing && !tool_io_count_original(dir, name, &original, &before,
                                                len < TOOL_FILE_DIFF_LIMIT ? before_text : NULL, &before_n)) {
            *err = "Error [EXECUTION_FAILED]: failed to capture existing file before write";
            goto done;
        }
        tool_count_lines(&after, bytes, len);
        size_t lines = after.lines + after.trailing_line;
        int length = existing ? asprintf(receipt, "Updated %s: %zu lines -> %zu lines.",
                                         absolute, before.lines + before.trailing_line, lines) :
                                asprintf(receipt, "Created new file: %s (%zu lines).", absolute, lines);
        if (length < 0) {
            *receipt = NULL;
            *err = "out of memory";
            goto done;
        }
    }
    char tmp[37];
    mode_t mode = existing ? original.st_mode : receipt ? 0644 : 0600;
    if (tool_io_prepare(dir, name, bytes, len, mode, tmp, &temp) < 0)
        goto done;
    if (tool_io_destination(dir, tmp, &current) == 1 && tool_io_same(&temp, &current)) {
        if (!existing) {
            result = renameat2(dir, tmp, dir, name, RENAME_NOREPLACE);
        } else if (tool_io_destination(dir, name, &current) == 1 &&
                   tool_io_same(&original, &current) &&
                   original.st_mode == current.st_mode &&
                   original.st_ctim.tv_sec == current.st_ctim.tv_sec &&
                   original.st_ctim.tv_nsec == current.st_ctim.tv_nsec) {
            result = renameat(dir, tmp, dir, name);
        }
    }
    if (result < 0) unlinkat(dir, tmp, 0);
    else if (receipt) tool_file_diff_set(absolute, before_text, before_n, bytes, len, 1, !existing);

done:
    if (dir >= 0) close(dir);
    free(absolute);
    if (result < 0 && receipt) {
        free(*receipt);
        *receipt = NULL;
    }
    if (result == 0) *err = NULL;
    return result;
}

int tool_save(const char *path, const char *bytes, size_t len, const char **err) {
    return tool_save_file(path, bytes, len, NULL, err);
}

TOOL_HANDLER(write_file) {
    const char *path = tool_str(args, "path");
    if (!path || !*path || strlen(path) != json_string_length(json_object_get(args, "path"))) {
        *err = "path must be a nonempty string without NUL bytes";
        return NULL;
    }
    json_t *value = json_object_get(args, "content");
    const char *content = json_string_value(value);
    if (!content) {
        *err = "content must be a string";
        return NULL;
    }
    size_t len = json_string_length(value);
    if (len > 1024u * 1024u) {
        *err = "content exceeds the 1 MiB file limit";
        return NULL;
    }
    char *receipt = NULL;
    return tool_save_file(path, content, len, &receipt, err) == 0 ? receipt : NULL;
}

typedef struct {
    char *bytes;
    size_t len;
} ToolEditAcl;

#ifdef __APPLE__
// macOS keeps an extended ACL alongside the mode. Compare its external form.
static bool tool_edit_acl_read(int fd, ToolEditAcl *acl) {
    *acl = (ToolEditAcl){0};
    errno = 0;
    acl_t value = acl_get_fd_np(fd, ACL_TYPE_EXTENDED);
    if (!value) return errno == ENOENT; // Only confirmed absence is a plain mode.
    ssize_t n = acl_size(value);
    char *bytes = n > 0 ? malloc((size_t)n) : NULL;
    bool ok = bytes && acl_copy_ext_native(bytes, value, n) == n;
    acl_free(value);
    if (!ok) {
        free(bytes);
        return false;
    }
    *acl = (ToolEditAcl){.bytes = bytes, .len = (size_t)n};
    return true;
}

static bool tool_edit_acl_set(int fd, const ToolEditAcl *acl) {
    acl_t value = acl_copy_int_native(acl->bytes);
    bool ok = value && acl_set_fd_np(fd, value, ACL_TYPE_EXTENDED) == 0;
    if (value) acl_free(value);
    return ok;
}

// A new file can inherit entries from its directory.
static bool tool_edit_acl_clear(int fd) {
    ToolEditAcl current;
    if (!tool_edit_acl_read(fd, &current)) return false;
    bool plain = current.len == 0;
    free(current.bytes);
    if (plain) return true;
    acl_t empty = acl_init(0);
    bool ok = empty && acl_set_fd_np(fd, empty, ACL_TYPE_EXTENDED) == 0;
    if (empty) acl_free(empty);
    return ok;
}
#else
// Linux stores POSIX access ACLs in this xattr. Use only descriptors that
// have already passed the regular-file checks; never resolve a new path here.
static const char tool_edit_access_acl[] = "system.posix_acl_access";

static bool tool_edit_acl_read(int fd, ToolEditAcl *acl) {
    *acl = (ToolEditAcl){0};
    ssize_t n = fgetxattr(fd, tool_edit_access_acl, NULL, 0);
    if (n < 0) return errno == ENODATA; // Only confirmed absence is a plain mode.
    if (n == 0 || n > 65536) return false; // Linux xattr value size limit.
    char *bytes = malloc((size_t)n);
    if (!bytes) return false;
    if (fgetxattr(fd, tool_edit_access_acl, bytes, (size_t)n) != n) {
        free(bytes);
        return false;
    }
    *acl = (ToolEditAcl){.bytes = bytes, .len = (size_t)n};
    return true;
}

static bool tool_edit_acl_set(int fd, const ToolEditAcl *acl) {
    return fsetxattr(fd, tool_edit_access_acl, acl->bytes, acl->len, 0) == 0;
}

static bool tool_edit_acl_clear(int fd) {
    return fremovexattr(fd, tool_edit_access_acl) == 0 || errno == ENODATA;
}
#endif

static bool tool_edit_acl_matches(int fd, const ToolEditAcl *expected) {
    ToolEditAcl current;
    if (!tool_edit_acl_read(fd, &current)) return false;
    bool same = current.len == expected->len &&
                (current.len == 0 || memcmp(current.bytes, expected->bytes, current.len) == 0);
    free(current.bytes);
    return same;
}

struct ToolEditSnapshot {
    char *absolute;
    const char *name; // points into absolute
    int dir;
    int original_fd; // pin the original inode so its identity cannot be recycled
    struct stat original;
    ToolEditAcl acl;
    bool acl_known;
    char *bytes;
    size_t len;
};

static const char tool_snapshot_conflict[] = "file changed; rerun edit";
static const char tool_snapshot_access_error[] = "could not preserve file owner, group, mode or access ACL";

bool tool_snapshot_same(const ToolEditSnapshot *a, const ToolEditSnapshot *b) {
    return a && b && tool_io_same(&a->original, &b->original);
}

static bool tool_io_same_metadata(const struct stat *a, const struct stat *b) {
    return tool_io_same(a, b) && a->st_mode == b->st_mode &&
           a->st_uid == b->st_uid && a->st_gid == b->st_gid &&
           a->st_nlink == b->st_nlink && a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec;
}

static bool tool_io_same_version(const struct stat *a, const struct stat *b) {
    return tool_io_same_metadata(a, b) && a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
           a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool tool_snapshot_parent_named(const ToolEditSnapshot *snap, bool writing) {
    // Reapply the same workspace policy, including its anchored root check,
    // and compare the current no-follow parent against the pinned one.
    const char *ignored, *name;
    char *absolute = tool_path(snap->absolute, writing, false, &ignored);
    if (!absolute) return false;
    int dir = tool_io_parent(absolute, false, &name);
    struct stat pinned, named;
    bool same = dir >= 0 && fstat(snap->dir, &pinned) == 0 && fstat(dir, &named) == 0 &&
                tool_io_same(&pinned, &named);
    if (dir >= 0) close(dir);
    free(absolute);
    return same;
}

static bool tool_snapshot_target_named(const ToolEditSnapshot *snap) {
    struct stat current;
    return tool_io_destination(snap->dir, snap->name, &current) == 1 &&
           tool_io_same_version(&snap->original, &current);
}

static bool tool_io_read_exact(int fd, size_t len, const char *bytes, char *capture) {
    char chunk[8192];
    for (size_t used = 0; used < len;) {
        size_t want = len - used;
        if (want > sizeof(chunk)) want = sizeof(chunk);
        char *buf = capture ? capture + used : chunk;
        ssize_t n = tool_io_read(fd, buf, want);
        if (n <= 0 || (!capture && memcmp(buf, bytes + used, (size_t)n) != 0)) return false;
        used += (size_t)n;
    }
    return tool_io_read(fd, chunk, 1) == 0;
}

// Capture the expected file, or compare it byte for byte, with a matching
// version on both sides of the read. Atime is intentionally not compared.
static bool tool_snapshot_read(const ToolEditSnapshot *snap, int fd, char *capture) {
    struct stat current;
    return fstat(fd, &current) == 0 && tool_io_same_version(&snap->original, &current) &&
           tool_io_read_exact(fd, snap->len, snap->bytes, capture) &&
           fstat(fd, &current) == 0 && tool_io_same_version(&snap->original, &current);
}

void tool_snapshot_close(ToolEditSnapshot *snap) {
    if (!snap) return;
    if (snap->original_fd >= 0) close(snap->original_fd);
    if (snap->dir >= 0) close(snap->dir);
    free(snap->absolute);
    free(snap->bytes);
    free(snap->acl.bytes);
    free(snap);
}

static ToolEditSnapshot *tool_snapshot_open_scoped(const char *path, size_t limit,
                                               char **original, size_t *len,
                                               const char **err, bool writing) {
    if (len) *len = 0;
    if (!original) {
        *err = "missing snapshot output";
        return NULL;
    }
    *original = NULL;
    char *absolute = tool_path(path, writing, false, err);
    if (!absolute) return NULL;
    ToolEditSnapshot *snap = calloc(1, sizeof(*snap));
    if (!snap) {
        free(absolute);
        *err = "out of memory";
        return NULL;
    }
    snap->absolute = absolute;
    snap->original_fd = -1;
    snap->dir = tool_io_parent(absolute, false, &snap->name);
    *err = "edit requires an accessible regular file with one link";
    if (snap->dir < 0 || tool_io_destination(snap->dir, snap->name, &snap->original) != 1) goto fail;
    if (limit == SIZE_MAX) --limit; // Reserve space for a trailing NUL.
    if (snap->original.st_size < 0 || (uintmax_t)snap->original.st_size > limit) {
        *err = "file exceeds read limit";
        goto fail;
    }
    snap->len = (size_t)snap->original.st_size;
    snap->original_fd = openat(snap->dir, snap->name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (snap->original_fd < 0) goto fail;
    snap->bytes = malloc(snap->len + 1);
    if (!snap->bytes) {
        *err = "out of memory";
        goto fail;
    }
    // Unknown ACL state blocks publication, but does not prevent preview.
    if (writing) snap->acl_known = tool_edit_acl_read(snap->original_fd, &snap->acl);
    if (!tool_snapshot_parent_named(snap, writing) ||
        !tool_snapshot_read(snap, snap->original_fd, snap->bytes) ||
        !tool_snapshot_target_named(snap) || !tool_snapshot_parent_named(snap, writing)) {
        *err = writing ? tool_snapshot_conflict : "context file changed during read; rerun edit";
        goto fail;
    }
    snap->bytes[snap->len] = '\0';
    *original = malloc(snap->len + 1);
    if (!*original) {
        *err = "out of memory";
        goto fail;
    }
    memcpy(*original, snap->bytes, snap->len + 1);
    if (len) *len = snap->len;
    *err = NULL;
    return snap;

fail:
    tool_snapshot_close(snap);
    return NULL;
}

ToolEditSnapshot *tool_snapshot_open(const char *path, size_t limit, char **original,
                                 size_t *len, const char **err) {
    return tool_snapshot_open_scoped(path, limit, original, len, err, true);
}

char *tool_edit_context_load(const char *path, size_t limit, size_t *len, const char **err) {
    char *text = NULL;
    ToolEditSnapshot *read = tool_snapshot_open_scoped(path, limit, &text, len, err, false);
    tool_snapshot_close(read);
    return text;
}

// Standalone edit promises a content-only change to ordinary file access.
// tool_save intentionally keeps its existing mode-only policy.
static bool tool_snapshot_copy_access(const ToolEditSnapshot *snap, int fd, struct stat *temp) {
    const struct stat *original = &snap->original;
    if (fstat(fd, temp) < 0) return false;
    uid_t uid = temp->st_uid == original->st_uid ? (uid_t)-1 : original->st_uid;
    gid_t gid = temp->st_gid == original->st_gid ? (gid_t)-1 : original->st_gid;
    if ((uid != (uid_t)-1 || gid != (gid_t)-1) && fchown(fd, uid, gid) < 0) return false;

    if (snap->acl.len != 0) {
#ifdef __APPLE__
        if (fchmod(fd, original->st_mode & 0777) < 0) return false;
#endif
        // Setting the ACL also sets the corresponding mode bits on Linux.
        if (!tool_edit_acl_set(fd, &snap->acl)) return false;
    } else {
        // A new temp can inherit a default ACL from its directory. Remove it
        // before chmod, which would otherwise enable its masked entries.
        if (!tool_edit_acl_clear(fd)) return false;
        if (fchmod(fd, original->st_mode & 0777) < 0) return false;
    }
    return fstat(fd, temp) == 0 && temp->st_uid == original->st_uid &&
           temp->st_gid == original->st_gid &&
           (temp->st_mode & 07777) == (original->st_mode & 0777) &&
           tool_edit_acl_matches(fd, &snap->acl);
}

static int tool_snapshot_prepare_fd(const ToolEditSnapshot *snap, int fd, const char *bytes,
                                  size_t len, struct stat *temp, const char **err) {
    if (tool_io_write(fd, bytes, len) < 0) return -1;
    if (!tool_snapshot_copy_access(snap, fd, temp)) {
        *err = tool_snapshot_access_error;
        return -1;
    }
    return tool_io_sync(fd);
}

static int tool_snapshot_prepare(const ToolEditSnapshot *snap, const char *bytes, size_t len,
                               char tmp[37], struct stat *temp, const char **err) {
    int fd = tool_io_temp(snap->dir, snap->name, tmp, O_WRONLY);
    if (fd < 0) return -1;
    int ready = tool_snapshot_prepare_fd(snap, fd, bytes, len, temp, err);
    if (close(fd) < 0) ready = -1;
    if (ready < 0) unlinkat(snap->dir, tmp, 0);
    return ready;
}

int tool_snapshot_save(ToolEditSnapshot *snap, const char *bytes, size_t len, const char **err) {
    if (!snap || (len && !bytes)) {
        *err = "missing edit snapshot or contents";
        return -1;
    }
    // Avoid preparing anything in an already stale or moved directory.
    if (!tool_snapshot_parent_named(snap, true) || !tool_snapshot_target_named(snap)) {
        *err = tool_snapshot_conflict;
        return -1;
    }
    if (!snap->acl_known) {
        *err = tool_snapshot_access_error;
        return -1;
    }
    char tmp[37];
    struct stat temp, current;
    *err = "could not save regular file";
    if (tool_snapshot_prepare(snap, bytes, len, tmp, &temp, err) < 0) {
        if (!tool_snapshot_parent_named(snap, true) || !tool_snapshot_target_named(snap))
            *err = tool_snapshot_conflict;
        return -1;
    }

    int result = -1;
    int fd = -1;
    if (tool_snapshot_target_named(snap))
        fd = openat(snap->dir, snap->name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    bool unchanged = fd >= 0 && tool_snapshot_read(snap, fd, NULL) &&
                     tool_edit_acl_matches(fd, &snap->acl);
    if (fd >= 0) close(fd);
    bool temp_named = tool_io_destination(snap->dir, tmp, &current) == 1 &&
                      tool_io_same_version(&temp, &current);
    if (!unchanged || !tool_snapshot_parent_named(snap, true) || !tool_snapshot_target_named(snap)) {
        *err = tool_snapshot_conflict;
    } else if (temp_named) {
        // Final recheck followed by atomic publication, not a kernel CAS
        // against other directory or file writers.
        result = renameat(snap->dir, tmp, snap->dir, snap->name);
        if (result < 0 && (!tool_snapshot_parent_named(snap, true) || !tool_snapshot_target_named(snap)))
            *err = tool_snapshot_conflict;
    }
    if (result < 0) unlinkat(snap->dir, tmp, 0);
    else *err = NULL;
    return result;
}

#define TOOL_EDIT_BATCH_MAX 8

typedef struct {
    const ToolEditSnapshot *snap;
    const char *bytes;
    size_t len;
    char tmp[37];
    int temp_fd; // Pins the prepared inode, even after exchanging its name.
    struct stat original, temp;
    bool ready;
    bool published;
    bool exchanged_version_known;
} ToolEditBatchEntry;

static bool tool_batch_named(int dir, const char *name, const struct stat *version) {
    struct stat current;
    return tool_io_destination(dir, name, &current) == 1 && tool_io_same_version(version, &current);
}

static bool tool_batch_exact(int fd, const struct stat *version, const char *bytes,
                           size_t len, const ToolEditAcl *acl) {
    struct stat current;
    return fstat(fd, &current) == 0 && tool_io_same_version(version, &current) &&
           lseek(fd, 0, SEEK_SET) == 0 && tool_io_read_exact(fd, len, bytes, NULL) &&
           tool_edit_acl_matches(fd, acl) && fstat(fd, &current) == 0 &&
           tool_io_same_version(version, &current);
}

static bool tool_batch_locations(const ToolEditBatchEntry *entry, bool swapped) {
    const ToolEditSnapshot *snap = entry->snap;
    const struct stat *target = swapped ? &entry->temp : &entry->original;
    const struct stat *backup = swapped ? &entry->original : &entry->temp;
    return tool_snapshot_parent_named(snap, true) && tool_batch_named(snap->dir, snap->name, target) &&
           (!entry->ready || tool_batch_named(snap->dir, entry->tmp, backup));
}

static bool tool_batch_check(const ToolEditBatchEntry *entry, bool swapped) {
    const ToolEditSnapshot *snap = entry->snap;
    if (!tool_snapshot_parent_named(snap, true) ||
        !tool_batch_exact(snap->original_fd, &entry->original, snap->bytes, snap->len, &snap->acl))
        return false;
    if (entry->ready && !tool_batch_exact(entry->temp_fd, &entry->temp, entry->bytes,
                                        entry->len, &snap->acl)) return false;
    return tool_batch_locations(entry, swapped);
}

// An exchange updates ctime. Accept the new ctimes only here, keeping the
// expected identity, metadata, exact content and ACL checks for both files.
static bool tool_batch_refresh(ToolEditBatchEntry *entry) {
    struct stat original, temp;
    if (fstat(entry->snap->original_fd, &original) < 0 || fstat(entry->temp_fd, &temp) < 0 ||
        !tool_io_same_metadata(&entry->original, &original) ||
        !tool_io_same_metadata(&entry->temp, &temp)) return false;
    entry->original = original;
    entry->temp = temp;
    return true;
}

static int tool_batch_exchange(const ToolEditBatchEntry *entry) {
    const ToolEditSnapshot *snap = entry->snap;
    return renameat2(snap->dir, entry->tmp, snap->dir, snap->name, RENAME_EXCHANGE);
}

static bool tool_batch_restore(ToolEditBatchEntry *entry) {
    if (!entry->published) return true;
    if (!entry->exchanged_version_known || !tool_batch_check(entry, true) ||
        tool_batch_exchange(entry) < 0 || !tool_batch_refresh(entry) || !tool_batch_check(entry, false))
        return false;
    entry->published = false;
    return true;
}

static bool tool_batch_remove_temp(const ToolEditBatchEntry *entry) {
    const ToolEditSnapshot *snap = entry->snap;
    if (entry->published) {
        // Only used after successful verification of the full batch. Keep the
        // backup on interference rather than removing a possible recovery file.
        if (!tool_batch_locations(entry, true)) return false;
    } else if (entry->ready) {
        if (!tool_batch_named(snap->dir, entry->tmp, &entry->temp)) return false;
    } else {
        // Preparation failed; no final version exists, but the fd still pins
        // the inode created with O_EXCL. Never remove a different name occupant.
        struct stat pinned, named;
        if (fstat(entry->temp_fd, &pinned) < 0 ||
            tool_io_destination(snap->dir, entry->tmp, &named) != 1 || !tool_io_same(&pinned, &named))
            return false;
    }
    return unlinkat(snap->dir, entry->tmp, 0) == 0;
}

int tool_snapshot_save_batch(ToolEditSnapshot *const *snaps, const char *const *bytes,
                           const size_t *lens, size_t count, const char **err) {
    *err = "invalid edit batch";
    if (!snaps || !bytes || !lens || !count || count > TOOL_EDIT_BATCH_MAX) return -1;
    ToolEditBatchEntry entries[TOOL_EDIT_BATCH_MAX];
    for (size_t i = 0; i < count; ++i) {
        if (!snaps[i]) return -1;
        for (size_t j = 0; j < i; ++j) {
            if (tool_snapshot_same(snaps[i], snaps[j])) {
                *err = "duplicate edit target";
                return -1;
            }
        }
        entries[i] = (ToolEditBatchEntry){.snap = snaps[i], .bytes = bytes[i], .len = lens[i],
                                       .temp_fd = -1, .original = snaps[i]->original};
    }
    for (size_t i = 0; i < count; ++i) {
        if (!snaps[i]->acl_known) {
            *err = tool_snapshot_access_error;
            return -1;
        }
        if (!tool_batch_check(&entries[i], false)) {
            *err = tool_snapshot_conflict;
            return -1;
        }
    }

    bool committed = false, restore_failed = false, cleanup_failed = false;
    *err = "could not prepare edit batch";
    for (size_t i = 0; i < count; ++i) {
        ToolEditBatchEntry *entry = &entries[i];
        if (!entry->bytes) continue;
        const ToolEditSnapshot *snap = entry->snap;
        // Recheck parent scope before creating a temp in the pinned directory.
        if (!tool_batch_locations(entry, false)) goto conflict;
        entry->temp_fd = tool_io_temp(snap->dir, snap->name, entry->tmp, O_RDWR);
        if (entry->temp_fd < 0 || tool_snapshot_prepare_fd(snap, entry->temp_fd, entry->bytes,
                                                        entry->len, &entry->temp, err) < 0)
            goto finish;
        entry->ready = true;
    }
    for (size_t i = 0; i < count; ++i)
        if (!tool_batch_check(&entries[i], false)) goto conflict;

    for (size_t i = 0; i < count; ++i) {
        ToolEditBatchEntry *entry = &entries[i];
        if (!entry->ready) continue;
        // Recheck scope and both expected names just before publication.
        // These guards are not a kernel CAS against external directory writers.
        if (!tool_batch_locations(entry, false)) goto conflict;
        if (tool_batch_exchange(entry) < 0) {
            *err = "could not exchange edit files; batch not applied";
            goto finish;
        }
        entry->published = true;
        entry->exchanged_version_known = tool_batch_refresh(entry);
        if (!entry->exchanged_version_known || !tool_batch_check(entry, true)) goto conflict;
    }
    // Include unstaged files and earlier targets in the final recheck before
    // releasing any backups, so detected interference can still be rolled back.
    for (size_t i = 0; i < count; ++i)
        if (!tool_batch_check(&entries[i], entries[i].published)) goto conflict;
    committed = true;
    goto finish;

 conflict:
    *err = tool_snapshot_conflict;
 finish:
    if (!committed) {
        for (size_t i = count; i > 0; --i)
            if (!tool_batch_restore(&entries[i - 1])) restore_failed = true;
    }
    for (size_t i = 0; i < count; ++i) {
        ToolEditBatchEntry *entry = &entries[i];
        if (entry->temp_fd < 0) continue;
        // An unverified or failed restoration may still need the backup.
        if ((committed || !entry->published) && !tool_batch_remove_temp(entry)) cleanup_failed = true;
        close(entry->temp_fd);
    }
    if (restore_failed) {
        *err = "partial edit: rollback incomplete; recovery files may remain";
        return -2;
    }
    if (cleanup_failed) {
        *err = committed ? "partial edit: batch cleanup incomplete; recovery files may remain" :
                           "edit batch cleanup incomplete; recovery files may remain";
        return -3;
    }
    if (!committed) return -1;
    *err = NULL;
    return 0;
}
