#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/magic.h>
#include <linux/openat2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#ifdef __APPLE__
#include <sys/mount.h>
#include <sys/param.h>
#else
#include <sys/vfs.h>
#endif
#include <unistd.h>

#define WORKSPACE_LIMIT 32

typedef struct {
    char *path;
    char *reason; // JSON-quoted for terminal-safe listing
    struct stat identity;
    unsigned id;
    bool write;
    bool configured_read; // read.dirs is policy, not a revocable session grant
} Workspace;

static Workspace primary;
static Workspace grants[WORKSPACE_LIMIT];
static unsigned next_id = 1;
static bool hide_cwd; // an agent's `workspace: none`
static bool exact_child_call;
static bool chat_bound;
static bool unconfirmed_cwd; // child cwd alone conveys no file-tool grant

static bool within(const char *path, const char *root)
{
    size_t n = strlen(root);
    if (n == 1 && *root == '/') return *path == '/'; // only read.dirs grants "/"
    return !strncmp(path, root, n) && (!path[n] || path[n] == '/');
}

#ifdef __APPLE__
// The default filesystem ignores case, so policy names must as well.
#define name_compare strncasecmp
#else
#define name_compare strncmp
#endif

static bool protected_tree(const char *path, const char *root)
{
    size_t n = strlen(root);
    return !name_compare(path, root, n) && (!path[n] || path[n] == '/');
}

static bool component(const char *path, const char *name)
{
    size_t n = strlen(name);
    for (const char *p = path; (p = strchr(p, '/')); ++p) {
        if (!name_compare(p + 1, name, n) && (!p[n + 1] || p[n + 1] == '/'))
            return true;
    }
    return false;
}

#ifdef __APPLE__
// Case folding also equates some non-ASCII text with ASCII names: ".\u00dfh"
// opens ".ssh". No supported name needs such text in, or directly under, a
// hidden component, so treat all of it as protected.
static bool folded_alias(const char *path)
{
    bool hidden = false, parent_hidden = false;
    for (const char *p = path; *p; ++p) {
        if (*p == '/') {
            parent_hidden = hidden;
            hidden = p[1] == '.';
        } else if ((unsigned char)*p >= 0x80 && (hidden || parent_hidden)) {
            return true;
        }
    }
    return false;
}
#endif

static bool protected(const char *path, bool writing)
{
#ifdef __APPLE__
    static const char *const trees[] = {"/dev", "/etc", "/private/etc", "/System", "/Library/Keychains"};
    if (folded_alias(path)) return true;
#else
    static const char *const trees[] = {"/proc", "/sys", "/dev", "/run", "/etc"};
#endif
    for (size_t i = 0; i < sizeof(trees) / sizeof(*trees); ++i)
        if (protected_tree(path, trees[i])) return true;
    const char *p = path;
    while ((p = strchr(p, '/'))) {
        if (protected_tree(p, "/.config/term-llm") || protected_tree(p, "/.local/state/term-llm") ||
            (protected_tree(p, "/.local/share/term-llm") && !(chat_bound && p < path + strlen(primary.path) && // the checkout itself, not a tree inside it
                protected_tree(p, "/.local/share/term-llm/worktrees") && within(path, primary.path)))) return true;
        ++p;
    }
    return (writing && component(path, ".git")) || component(path, ".ssh") ||
           component(path, ".gnupg") || component(path, ".aws");
}

// Deliberately reject all '..', including in a path that could clean back
// inside a workspace. Do not normalize away potentially unsafe components.
static bool normalize(const char *path, const char *base, char out[PATH_MAX])
{
    if (!path || !*path || strnlen(path, PATH_MAX) == PATH_MAX) return false;
    size_t used = 0;
    if (*path != '/') {
        if (!base) return false;
        used = strlen(base);
        memcpy(out, base, used);
    }
    while (*path) {
        while (*path == '/') ++path;
        if (!*path) break;
        const char *start = path;
        while (*path && *path != '/') {
            unsigned char c = (unsigned char)*path;
            if (c < 32 || c == 127 || (c == 0xc2 && (unsigned char)path[1] >= 0x80 &&
                                      (unsigned char)path[1] <= 0x9f)) return false;
            ++path;
        }
        size_t n = (size_t)(path - start);
        if (n == 1 && start[0] == '.') continue;
        if ((n == 2 && !memcmp(start, "..", 2)) || n > NAME_MAX || used + 1 + n >= PATH_MAX)
            return false;
        out[used++] = '/';
        memcpy(out + used, start, n);
        used += n;
    }
    if (!used) out[used++] = '/';
    out[used] = '\0';
    return true;
}

#ifdef __APPLE__
static bool safe_filesystem(int fd)
{
    struct statfs fs;
    return fstatfs(fd, &fs) == 0 && strcmp(fs.f_fstypename, "devfs") && strcmp(fs.f_fstypename, "fdesc");
}
#else
static bool safe_filesystem(int fd)
{
    struct statfs fs;
    if (fstatfs(fd, &fs) < 0) return false;
    switch (fs.f_type) {
    case PROC_SUPER_MAGIC:
    case SYSFS_MAGIC:
    case DEVPTS_SUPER_MAGIC:
    case CGROUP_SUPER_MAGIC:
    case CGROUP2_SUPER_MAGIC:
    case DEBUGFS_MAGIC:
    case TRACEFS_MAGIC:
    case SECURITYFS_MAGIC:
        return false;
    default:
        return true;
    }
}
#endif

// Walk anchored directory descriptors, rejecting symlinks before traversing
// them. Also verify that a grant still names the directory that was approved.
static bool walk(char *path, const Workspace *scope, bool missing_ok,
                 bool directory, struct stat *result, bool *missing)
{
    if (missing) *missing = false;
    int fd = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return false;
    bool seen = !scope || !strcmp(scope->path, "/"), ok = false;
    for (char *p = path + 1; *p;) {
        char *slash = strchr(p, '/');
        if (slash) *slash = '\0';
        int next = openat(fd, p, O_PATH | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
        int open_error = errno;
        bool root = scope && !strcmp(path, scope->path);
        if (slash) *slash = '/';
        if (next < 0) {
            bool absent = seen && open_error == ENOENT;
            if (missing) *missing = absent;
            ok = missing_ok && absent;
            break;
        }
        close(fd);
        fd = next;
        struct stat st;
        if (fstat(fd, &st) < 0 || (!S_ISDIR(st.st_mode) && !S_ISREG(st.st_mode)) ||
            ((slash || directory || root) && !S_ISDIR(st.st_mode)) || !safe_filesystem(fd)) break;
        if (root) {
            if (st.st_dev != scope->identity.st_dev || st.st_ino != scope->identity.st_ino) break;
            seen = true;
        }
        if (!slash) {
            if (result) *result = st;
            ok = seen;
            break;
        }
        p = slash + 1;
    }
    close(fd);
    return ok;
}

static bool init_primary(const char **err)
{
    if (primary.path) return true;
    char cwd[PATH_MAX], path[PATH_MAX];
    if (!getcwd(cwd, sizeof(cwd)) || !normalize(cwd, NULL, path) || !strcmp(path, "/") ||
        protected(path, false) || !walk(path, NULL, false, true, &primary.identity, NULL)) {
        *err = "current workspace is not an accessible, safe directory";
        return false;
    }
    primary.path = strdup(path);
    primary.write = true;
    if (!primary.path) *err = "out of memory";
    return primary.path != NULL;
}

static Workspace *covering(const char *path, bool writing, bool include_configured)
{
    if ((!unconfirmed_cwd || exact_child_call) && (writing || !hide_cwd) && within(path, primary.path)) return &primary;
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i)
        if (grants[i].path && (include_configured || !grants[i].configured_read) &&
            (!writing || grants[i].write) && within(path, grants[i].path))
            return &grants[i];
    return NULL;
}

static char *resolve_path(const char *input, bool writing, bool missing_ok, bool shell_dir, const char **err)
{
    if (!init_primary(err)) return NULL;
    char path[PATH_MAX];
    if (!normalize(input, primary.path, path) || protected(path, writing)) {
        bool traversal = input && (!strncmp(input, "../", 3) || !strcmp(input, "..") || component(input, ".."));
        *err = traversal ? "Error [PERMISSION_DENIED]: invalid or protected workspace path" :
            "invalid or protected workspace path";
        return NULL;
    }
    Workspace *scope = covering(path, writing, true);
    // This only validates where an independently approved shell action runs.
    // Never use it for file operations or as approval of the shell itself.
    if (shell_dir && unconfirmed_cwd && !hide_cwd && within(path, primary.path)) scope = &primary;
    if (!scope) {
        *err = unconfirmed_cwd && within(path, primary.path) ?
            "PERMISSION_DENIED: proposed primary workspace requires explicit human read/write confirmation: interactive approval unavailable" :
            "Error [PERMISSION_DENIED]: path is outside the permitted workspace scope";
        return NULL;
    }
    bool missing;
    if (!walk(path, scope, missing_ok, false, NULL, &missing)) {
        *err = missing ? "Error [FILE_NOT_FOUND]: workspace path is missing" :
            "workspace path is missing, unsafe, or inaccessible";
        return NULL;
    }
    char *out = strdup(path);
    if (!out) *err = "out of memory";
    return out;
}

char *tool_path(const char *input, bool writing, bool missing_ok, const char **err)
{
    return resolve_path(input, writing, missing_ok, false, err);
}

char *tool_shell_directory(const char *path, const char **err)
{
    return resolve_path(path, false, false, true, err);
}

static int child_open_at(int dir, const char *path, int flags, bool no_mount)
{
    struct open_how how = {
        .flags = O_PATH | O_CLOEXEC | flags,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS |
                   (no_mount ? RESOLVE_NO_XDEV : 0),
    };
    // Deliberately no fallback: an older kernel must not weaken child scope.
    return (int)syscall(SYS_openat2, dir, path, &how, sizeof(how));
}

#ifdef __APPLE__
bool tool_child_same_directory(int a, int b)
{
    // macOS has no bind mounts, so device and inode identify a location.
    struct stat first, second;
    return fstat(a, &first) == 0 && fstat(b, &second) == 0 && S_ISDIR(first.st_mode) &&
           S_ISDIR(second.st_mode) && first.st_dev == second.st_dev && first.st_ino == second.st_ino;
}
#else
bool tool_child_same_directory(int a, int b)
{
    const unsigned mask = STATX_TYPE | STATX_INO | STATX_MNT_ID;
    struct statx first, second;
    return statx(a, "", AT_EMPTY_PATH, mask, &first) == 0 &&
           statx(b, "", AT_EMPTY_PATH, mask, &second) == 0 &&
           (first.stx_mask & mask) == mask && (second.stx_mask & mask) == mask &&
           S_ISDIR(first.stx_mode) && S_ISDIR(second.stx_mode) &&
           first.stx_mnt_id == second.stx_mnt_id && first.stx_ino == second.stx_ino &&
           first.stx_dev_major == second.stx_dev_major && first.stx_dev_minor == second.stx_dev_minor;
}
#endif

// The named location must still identify the pinned directory, not a new
// directory or a bind mount of the same inode. Mounts above it are allowed.
static bool child_at_location(int fd, const char *absolute)
{
    int slash = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (slash < 0) return false;
    int named = child_open_at(slash, absolute + 1, O_DIRECTORY, false);
    close(slash);
    if (named < 0) return false;
    bool same = tool_child_same_directory(fd, named);
    close(named);
    return same;
}

static int pin_child_directory(const char *cwd, char **absolute, bool proper_descendant, const char **err)
{
    if (absolute) *absolute = NULL;
    if (!init_primary(err)) return -1;
    const char *nonblank = cwd;
    while (nonblank && isspace((unsigned char)*nonblank)) ++nonblank;
    char path[PATH_MAX];
    if (!nonblank || !*nonblank || !normalize(cwd, primary.path, path) ||
        !within(path, primary.path) || (proper_descendant && !strcmp(path, primary.path)) ||
        protected(path, !proper_descendant)) {
        *err = proper_descendant ? "child read scope must be a safe, proper descendant of the primary workspace" :
            "PERMISSION_DENIED: child cwd must remain within the parent workspace";
        return -1;
    }

    int parent = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC);
    struct stat st;
    if (parent < 0 || fstat(parent, &st) < 0 || st.st_dev != primary.identity.st_dev ||
        st.st_ino != primary.identity.st_ino || !safe_filesystem(parent) ||
        !child_at_location(parent, primary.path)) {
        if (parent >= 0) close(parent);
        *err = "primary workspace identity could not be verified";
        return -1;
    }
    const char *relative = !strcmp(path, primary.path) ? "." : path + strlen(primary.path) + 1;
    int fd = child_open_at(parent, relative, O_DIRECTORY, true);
    close(parent);
    if (fd < 0 || !safe_filesystem(fd) || !child_at_location(fd, path)) {
        if (fd >= 0) close(fd);
        *err = "child read scope is missing, unsafe, or inaccessible";
        return -1;
    }
    if (absolute) *absolute = strdup(path);
    if (absolute && !*absolute) {
        close(fd);
        *err = "out of memory";
        return -1;
    }
    return fd;
}

int tool_child_pin(const char *cwd, char **absolute, const char **err)
{
    return pin_child_directory(cwd, absolute, true, err);
}

int tool_private_child_pin(const char *cwd, const char **err)
{
    return pin_child_directory(cwd && *cwd ? cwd : ".", NULL, false, err);
}

// Reopen only the verified O_PATH inode for data. Use the kernel's procfs
// magic link, not the requested filename, so a replacement cannot redirect it.
#ifdef __APPLE__
static int child_reopen_file(int inode)
{
    return term_mac_reopen(inode, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
}
#else
static int child_reopen_file(int inode)
{
    int proc = open("/proc", O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (proc < 0) return -1;
    struct statfs fs;
    char self[64];
    const size_t capacity = sizeof(self) - sizeof("/fd");
    ssize_t n = fstatfs(proc, &fs) == 0 && fs.f_type == PROC_SUPER_MAGIC
        ? readlinkat(proc, "self", self, capacity) : -1;
    bool valid = n > 0 && (size_t)n < capacity;
    for (ssize_t i = 0; valid && i < n; ++i) valid = self[i] >= '0' && self[i] <= '9';
    int dir = -1;
    if (valid) {
        memcpy(self + n, "/fd", sizeof("/fd"));
        dir = child_open_at(proc, self, O_DIRECTORY, true);
    }
    close(proc);
    if (dir < 0) return -1;
    char name[32];
    snprintf(name, sizeof(name), "%d", inode);
    int fd = openat(dir, name, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    close(dir);
    return fd;
}
#endif

static bool child_single_regular(int fd, struct stat *st)
{
    return fstat(fd, st) == 0 && S_ISREG(st->st_mode) && st->st_nlink == 1;
}

bool tool_child_root_valid(int rootfd, const char *root)
{
    char normalized[PATH_MAX];
    int flags = fcntl(rootfd, F_GETFL);
    return flags >= 0 && (flags & O_PATH) && normalize(root, NULL, normalized) &&
           !strcmp(root, normalized) && strcmp(root, "/") && !protected(root, false) &&
           safe_filesystem(rootfd) && child_at_location(rootfd, root);
}

int tool_child_open_read(int rootfd, const char *root, const char *input, const char **err)
{
    char path[PATH_MAX];
    if (!tool_child_root_valid(rootfd, root)) {
        *err = "child read scope no longer identifies an approved directory";
        return -1;
    }
    *err = "path is outside or protected within the child read scope";
    if (!normalize(input, root, path) || !within(path, root) || !strcmp(path, root) ||
        protected(path, false)) return -1;
    const char *relative = path + strlen(root) + 1;
    if (*relative == '.') return -1;
    for (const char *p = relative; (p = strchr(p, '/')); ++p)
        if (p[1] == '.') return -1;
    *err = "child read path is missing, unsafe, or inaccessible";
    int inode = child_open_at(rootfd, relative, 0, true);
    if (inode < 0) return -1;
    if (tool_config_read_protected(path, inode)) {
        close(inode);
        *err = "path is protected within the child read scope";
        return -1;
    }
    struct stat checked, opened;
    int fd = -1;
    if (child_single_regular(inode, &checked) && child_at_location(rootfd, root)) {
        fd = child_reopen_file(inode);
        if (fd >= 0 && (!child_single_regular(fd, &opened) || checked.st_dev != opened.st_dev ||
                        checked.st_ino != opened.st_ino || !child_at_location(rootfd, root))) {
            close(fd);
            fd = -1;
        }
    }
    close(inode);
    if (fd >= 0) *err = NULL;
    return fd;
}

static void release(Workspace *w)
{
    free(w->path);
    free(w->reason);
    *w = (Workspace){0};
}

void tool_workspace_close(void)
{
    release(&primary);
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i) release(&grants[i]);
    next_id = 1;
    chat_bound = false;
    hide_cwd = unconfirmed_cwd = exact_child_call = false;
}

// An explicit terminal operation may replace the primary checkout, not the
// policy: configured grants, hidden cwd, and protected path checks stay intact.
bool tool_workspace_chat_bind(const char *dir, const char **err)
{
    char real[PATH_MAX], path[PATH_MAX];
    Workspace candidate = {.write = true};
    if (unconfirmed_cwd || !dir || *dir != '/' || !realpath(dir, real) ||
        !normalize(real, NULL, path) || !strcmp(path, "/") ||
        !walk(path, NULL, false, true, &candidate.identity, NULL)) {
        *err = "worktree directory is not accessible";
        return false;
    }
    candidate.path = strdup(path);
    if (!candidate.path) { *err = "out of memory"; return false; }
    release(&primary);
    primary = candidate;
    chat_bound = true;
    return true;
}

bool tool_workspace_chat_bound(void) { return chat_bound; }

void tool_workspace_hide_cwd(void) { hide_cwd = true; }
void tool_workspace_require_confirmation(void) { unconfirmed_cwd = true; }

// Route a proposed cwd access to direct human confirmation before allowing
// the exact call. Configured grants still take precedence over a new prompt.
bool tool_workspace_child_pending(const char *input, bool writing)
{
    const char *err = NULL;
    char path[PATH_MAX];
    return unconfirmed_cwd && !hide_cwd && init_primary(&err) &&
        normalize(input,primary.path,path) && !protected(path,writing) && within(path,primary.path) &&
        !covering(path,writing,true);
}

void tool_workspace_child_exact(bool enabled) { exact_child_call = enabled; }

// The profile names this directory, so resolve its symlinks once here. Later
// paths are still walked without following any.
bool tool_workspace_read_grant(const char *dir, bool write, const char **err)
{
    char joined[PATH_MAX], real[PATH_MAX], path[PATH_MAX];
    struct stat st;
    if (!init_primary(err)) return false;
    *err = "read directory is missing, protected or inaccessible";
    if (!normalize(dir, primary.path, joined) || !realpath(joined, real) ||
        !normalize(real, NULL, path) || (write && !strcmp(path, "/")) ||
        protected(path, write)) return false;
    if (!strcmp(path, "/")) {
        if (stat(path, &st)) return false;
    } else if (!walk(path, NULL, false, true, &st, NULL)) {
        return false;
    }
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i) {
        if (grants[i].path) continue;
        grants[i] = (Workspace){.path = strdup(path), .identity = st, .write = write, .configured_read = true};
        if (!grants[i].path) break;
        return true;
    }
    *err = "too many read directories";
    return false;
}

const char *tool_workspace_write_grant_dir(const char *input)
{
    const char *err = NULL;
    char *resolved = input ? tool_path(input, true, true, &err) : NULL;
    if (!resolved) return NULL;
    const char *dir = NULL;
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i) {
        if (grants[i].path && grants[i].write && grants[i].configured_read &&
            within(resolved, grants[i].path)) {
            dir = grants[i].path;
            break;
        }
    }
    free(resolved);
    return dir;
}

static void workspace_id(const Workspace *w, char out[32])
{
    if (!w->id) strcpy(out, "primary");
    else snprintf(out, 32, "workspace-%u", w->id);
}

static const char *access_name(const Workspace *w)
{
    return w->write ? "write" : "read";
}

static int compare_workspace_path(const void *a, const void *b)
{
    const Workspace *const *left = a, *const *right = b;
    return strcmp((*left)->path, (*right)->path);
}

static char *list(const char **err)
{
    const Workspace *listed[WORKSPACE_LIMIT + 1];
    size_t count = 0;
    if (primary.path && !hide_cwd && !unconfirmed_cwd) listed[count++] = &primary;
    size_t additional = count;
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i)
        if (grants[i].path && !grants[i].configured_read) listed[count++] = &grants[i];
    if (!count) return strdup("No session workspace capabilities are bound.");
    qsort(listed + additional, count - additional, sizeof(*listed), compare_workspace_path);

    char *out = NULL;
    size_t size = 0;
    FILE *stream = open_memstream(&out, &size);
    if (!stream) {
        *err = "could not format workspace list";
        return NULL;
    }
    bool ok = fputs("Session workspace capabilities:", stream) >= 0;
    for (size_t i = 0; ok && i < count; ++i) {
        const Workspace *w = listed[i];
        char id[32];
        workspace_id(w, id);
        ok = fprintf(stream, "\n- id=%s path=%s access=%s status=confirmed provenance=%s kind=%s%s%s",
                     id, w->path, access_name(w), w->id ? "user" : "cwd", w->id ? "additional" : "primary",
                     w->reason ? " reason=" : "", w->reason ? w->reason : "") >= 0;
    }
    if (fclose(stream) != 0 || !ok) {
        free(out);
        *err = "could not format workspace list";
        return NULL;
    }
    return out;
}

static char *grant_result(const Workspace *w, bool changed, const char **err)
{
    char id[32], *out;
    workspace_id(w, id);
    if (asprintf(&out, "Workspace %s: id=%s path=%s access=%s provenance=%s (session runtime only)",
                 changed ? "granted" : "already granted", id, w->path, access_name(w),
                 w->id ? "user" : "cwd") >= 0) return out;
    *err = "could not format workspace grant";
    return NULL;
}

static char *grant(json_t *args, const char *input, const char *access, const char *reason,
                   const char **err)
{
    char path[PATH_MAX];
    bool write = access && !strcmp(access, "write");
    if (access && !write && strcmp(access, "read")) {
        *err = "workspace access must be read or write";
        return NULL;
    }
    if (!reason || strnlen(reason, 1025) > 1024) {
        *err = "workspace grant requires a reason of at most 1024 bytes";
        return NULL;
    }
    const char *text = reason;
    while (isspace((unsigned char)*text)) ++text;
    if (!*text || !normalize(input, primary.path, path) || !strcmp(path, "/") ||
        protected(path, write)) {
        *err = "workspace grant requires a safe directory and nonblank reason";
        return NULL;
    }
    struct stat st;
    Workspace *existing = covering(path, write, false);
    if (!walk(path, existing, false, true, &st, NULL)) {
        *err = "workspace directory is unsafe or inaccessible";
        return NULL;
    }
    if (existing) return grant_result(existing, false, err);

    Workspace *slot = NULL;
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i) {
        if (grants[i].configured_read) continue;
        if (grants[i].path && !strcmp(grants[i].path, path)) {
            slot = &grants[i];
            if (st.st_dev != slot->identity.st_dev || st.st_ino != slot->identity.st_ino) {
                *err = "workspace directory changed; revoke its old grant first";
                return NULL;
            }
            break;
        }
        if (!grants[i].path && !slot) slot = &grants[i];
    }
    if (!slot || (!slot->id && next_id == UINT_MAX)) {
        *err = "workspace grant limit reached";
        return NULL;
    }
    Workspace candidate = {.path = strdup(path), .identity = st,
                           .reason = json_dumps(json_object_get(args, "reason"), JSON_ENCODE_ANY | JSON_ENSURE_ASCII),
                           .id = slot->id ? slot->id : next_id, .write = write};
    char *out = NULL;
    if (candidate.path && candidate.reason) out = grant_result(&candidate, true, err);
    else *err = "out of memory";
    if (!out) {
        release(&candidate);
        return NULL;
    }
    if (!slot->id) ++next_id;
    release(slot);
    *slot = candidate;
    return out;
}

static char *revoke_grant(const char *path, const char *id, const char **err)
{
    const char *selector = id && *id ? id : path;
    if (!selector || !*selector) {
        *err = "INVALID_PARAMS: grant_id or path is required";
        return NULL;
    }
    if (!strcmp(selector, "primary") || !strcmp(selector, primary.path)) {
        *err = "PERMISSION_DENIED: the primary workspace cannot be revoked; rebind the session workspace instead";
        return NULL;
    }
    for (size_t i = 0; i < WORKSPACE_LIMIT; ++i) {
        Workspace *w = &grants[i];
        if (!w->path || w->configured_read) continue;
        char current_id[32];
        workspace_id(w, current_id);
        if (strcmp(selector, current_id) && strcmp(selector, w->path)) continue;
        char *out;
        if (asprintf(&out, "Revoked workspace grant: id=%s path=%s access=%s",
                     current_id, w->path, access_name(w)) < 0) {
            *err = "could not format workspace revocation";
            return NULL;
        }
        release(w);
        return out;
    }
    char *out = strdup("No matching additional workspace grant.");
    if (!out) *err = "out of memory";
    return out;
}

TOOL_HANDLER(manage_workspace)
{
    if (!json_is_object(args)) {
        *err = "invalid manage_workspace arguments";
        return NULL;
    }
    const char *key;
    json_t *value;
    json_object_foreach(args, key, value) {
        if ((strcmp(key, "action") && strcmp(key, "path") && strcmp(key, "access") &&
             strcmp(key, "reason") && strcmp(key, "grant_id")) || !json_is_string(value) ||
            strlen(json_string_value(value)) != json_string_length(value)) {
            *err = "invalid manage_workspace arguments";
            return NULL;
        }
    }
    const char *action = tool_str(args, "action"), *path = tool_str(args, "path");
    const char *access = tool_str(args, "access"), *reason = tool_str(args, "reason");
    const char *id = tool_str(args, "grant_id");
    if (action && !strcmp(action, "list") && !path && !access && !reason && !id)
        return init_primary(err) ? list(err) : NULL;
    if (action && !strcmp(action, "grant") && path && !id)
        return init_primary(err) ? grant(args, path, access, reason, err) : NULL;
    if (action && !strcmp(action, "revoke") && !access && !reason)
        return init_primary(err) ? revoke_grant(path, id, err) : NULL;
    *err = "invalid arguments for workspace grant, revoke, or list";
    return NULL;
}
