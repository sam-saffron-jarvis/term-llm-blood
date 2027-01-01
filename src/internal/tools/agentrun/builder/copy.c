#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/builder/copy.h"
#include "internal/tools/local_tools.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/magic.h>
#include <linux/openat2.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#ifdef __APPLE__
#include <sys/mount.h>
#include <sys/param.h>
#else
#include <sys/vfs.h>
#endif
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#define BUILD_TEMP_ROOT "/private/tmp" /* /tmp is a symlink */
#else
#define BUILD_TEMP_ROOT "/tmp"
#endif
#define BUILD_TEMP BUILD_TEMP_ROOT "/term-build-XXXXXX"
#define BUILD_RESOLVE (RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS)

struct build_copy {
    int tmp, parent, baseline, workspace;
    char root[sizeof BUILD_TEMP];
    char path[sizeof BUILD_TEMP + sizeof "/workspace"];
};

struct transfer {
    int source, proc;
    const char *absolute, *error;
    struct timespec deadline;
    unsigned entries;
    size_t bytes;
    char path[PATH_MAX];
};

static int open_beneath(int dir, const char *name, int flags, bool mounts) {
    const struct open_how how = {
        .flags = flags | O_CLOEXEC,
        .resolve = BUILD_RESOLVE | (mounts ? 0 : RESOLVE_NO_XDEV),
    };
    return (int)syscall(SYS_openat2, dir, name, &how, sizeof how);
}

#ifdef __APPLE__
static bool local_filesystem(int fd) {
    struct statfs fs;
    return fstatfs(fd, &fs) == 0 && (fs.f_flags & MNT_LOCAL) &&
           (!strcmp(fs.f_fstypename, "apfs") || !strcmp(fs.f_fstypename, "hfs"));
}
#else
static bool local_filesystem(int fd) {
    struct statfs fs;
    if (fstatfs(fd, &fs) < 0) return false;
    switch ((unsigned long)fs.f_type) {
    case EXT4_SUPER_MAGIC: case TMPFS_MAGIC: case OVERLAYFS_SUPER_MAGIC:
    case BTRFS_SUPER_MAGIC: case XFS_SUPER_MAGIC: case F2FS_SUPER_MAGIC:
        return true;
    default:
        return false;
    }
}
#endif

static int fail(char *error, size_t cap, const char *reason) {
    if (error && cap) snprintf(error, cap, "%s", reason);
    return -1;
}

int build_copy_pin(const char *absolute_path, char *error, size_t cap) {
    if (!absolute_path || absolute_path[0] != '/' || !absolute_path[1])
        return fail(error, cap, "build source must be an approved project directory");
    int slash = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    int fd = slash < 0 ? -1 : open_beneath(slash, absolute_path + 1, O_PATH | O_DIRECTORY, true);
    if (slash >= 0) close(slash);
    if (fd < 0 || !local_filesystem(fd) || !tool_child_root_valid(fd, absolute_path)) {
        if (fd >= 0) close(fd);
        return fail(error, cap, "cannot pin build source on a supported local filesystem");
    }
    if (error && cap) *error = 0;
    return fd;
}

static bool same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static bool same_time(struct timespec a, struct timespec b) {
    return a.tv_sec == b.tv_sec && a.tv_nsec == b.tv_nsec;
}

static bool unchanged(const struct stat *a, const struct stat *b) {
    return same_inode(a, b) && a->st_nlink == b->st_nlink && a->st_mode == b->st_mode &&
           a->st_uid == b->st_uid && a->st_gid == b->st_gid && a->st_size == b->st_size &&
           same_time(a->st_ctim, b->st_ctim) && same_time(a->st_mtim, b->st_mtim);
}

#ifdef __APPLE__
/* No descriptor view is needed: pinned inodes are reopened directly. The
 * root directory only stands in for the one Linux keeps open. */
static int proc_fd_directory(void) { return open("/", O_PATH | O_DIRECTORY | O_CLOEXEC); }

static ssize_t pinned_path(int proc, int fd, char *path, size_t cap) {
    char name[PATH_MAX];
    (void)proc;
    if (fcntl(fd, F_GETPATH, name) < 0) return -1;
    size_t n = strlen(name);
    if (n > cap) n = cap;
    memcpy(path, name, n);
    return (ssize_t)n;
}

static int reopen_pinned(int proc, int fd) {
    (void)proc;
    return term_mac_reopen(fd, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
}
#else
/* Open the trusted proc fd view once. Only numeric names of already pinned
 * descriptors are reopened for contents; never open an unvetted source leaf. */
static int proc_fd_directory(void) {
    int proc = open("/proc", O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (proc < 0) return -1;
    struct statfs fs;
    char self[64];
    const size_t cap = sizeof self - sizeof "/fd";
    ssize_t n = fstatfs(proc, &fs) == 0 && fs.f_type == PROC_SUPER_MAGIC
        ? readlinkat(proc, "self", self, cap) : -1;
    bool valid = n > 0 && (size_t)n < cap;
    for (ssize_t i = 0; valid && i < n; i++) valid = self[i] >= '0' && self[i] <= '9';
    int fd = -1;
    if (valid) {
        memcpy(self + n, "/fd", sizeof "/fd");
        fd = open_beneath(proc, self, O_PATH | O_DIRECTORY, false);
    }
    close(proc);
    return fd;
}

static ssize_t pinned_path(int proc, int fd, char *path, size_t cap) {
    char name[32];
    snprintf(name, sizeof name, "%d", fd);
    return readlinkat(proc, name, path, cap);
}

static int reopen_pinned(int proc, int fd) {
    char name[32];
    snprintf(name, sizeof name, "%d", fd);
    return openat(proc, name, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
}
#endif

static bool exclude_name(const char *name) {
    static const char *const names[] = {
        "credential", "credentials", "credential.json", "credentials.json", "credentials.yaml",
        "credentials.yml", "secret", "secrets", "secrets.json", "secrets.yaml", "secrets.yml",
        "token", "tokens", "token.json", "tokens.json", "auth.json", "service-account.json",
        "private_key", "private-key", "api_key", "api-key", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
        "credentials.txt", "secrets.txt", "token.txt", "api_key.txt", "node_modules", "__pycache__",
    };
    static const char *const suffixes[] = {".env", ".pem", ".key", ".p12", ".pfx", ".kdbx", ".keystore"};
    if (name[0] == '.') return true;
    for (size_t i = 0; i < sizeof names / sizeof *names; i++)
        if (!strcasecmp(name, names[i])) return true;
    const char *suffix = strrchr(name, '.');
    for (size_t i = 0; suffix && i < sizeof suffixes / sizeof *suffixes; i++)
        if (!strcasecmp(suffix, suffixes[i])) return true;
    return false;
}

static bool safe_name(const char *name) {
    for (const unsigned char *p = (const unsigned char *)name; *p; p++)
        if (*p < 32 || *p == 127 || *p == '\\' ||
            (*p == 0xc2 && p[1] >= 0x80 && p[1] <= 0x9f)) return false;
    return true;
}

static bool stopped(const struct transfer *t) {
    struct timespec now;
    sigset_t pending;
    return clock_gettime(CLOCK_MONOTONIC, &now) < 0 || now.tv_sec > t->deadline.tv_sec ||
           (now.tv_sec == t->deadline.tv_sec && now.tv_nsec >= t->deadline.tv_nsec) ||
           sigpending(&pending) < 0 || sigismember(&pending, SIGINT) || sigismember(&pending, SIGTERM) ||
           sigismember(&pending, SIGHUP) || sigismember(&pending, SIGQUIT);
}

static bool copy_regular(struct transfer *t, int inode, const struct stat *before,
                         int dst, const char *name) {
    if (before->st_nlink != 1) {
        t->error = "build source contains a hard-linked file";
        return false;
    }
    if (before->st_size < 0 || before->st_size > BUILD_COPY_MAX_FILE ||
        (size_t)before->st_size > BUILD_COPY_MAX_BYTES - t->bytes) {
        t->error = "build source exceeds the snapshot byte limit";
        return false;
    }
    int in = reopen_pinned(t->proc, inode);
    int out = -1;
    struct stat after;
    bool ok = in >= 0 && fstat(in, &after) == 0 && unchanged(before, &after);
    if (ok) out = openat(dst, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    ok = ok && out >= 0;
    size_t left = (size_t)before->st_size;
    char buf[32768];
    while (ok && left) {
        if (stopped(t)) {
            t->error = "build snapshot interrupted or timed out";
            ok = false;
            break;
        }
        ssize_t n = read(in, buf, left < sizeof buf ? left : sizeof buf);
        if (n <= 0) { ok = false; break; }
        for (ssize_t i = 0; i < n;) {
            ssize_t w = write(out, buf + i, (size_t)(n - i));
            if (w <= 0) { ok = false; break; }
            i += w;
        }
        left -= (size_t)n;
    }
    if (ok) ok = fstat(in, &after) == 0 && unchanged(before, &after) &&
                 fchmod(out, before->st_mode & 0777) == 0;
    if (out >= 0 && close(out) < 0) ok = false;
    if (in >= 0) close(in);
    if (ok) t->bytes += (size_t)before->st_size;
    return ok;
}

static bool copy_directory(struct transfer *t, int inode, const struct stat *before,
                           int dst, size_t prefix, unsigned depth) {
    int dir_fd = open_beneath(inode, ".", O_RDONLY | O_DIRECTORY, false);
    if (dir_fd < 0) return false;
    DIR *dir = fdopendir(dir_fd);
    if (!dir) { close(dir_fd); return false; }
    bool ok = true;
    const struct dirent *entry;
    for (;;) {
        errno = 0;
        entry = readdir(dir);
        if (!entry) { ok = errno == 0; break; }
        const char *name = entry->d_name;
        if (!strcmp(name, ".") || !strcmp(name, "..")) continue;
        if (stopped(t)) {
            t->error = "build snapshot interrupted or timed out";
            ok = false;
            break;
        }
        if (++t->entries > BUILD_COPY_MAX_ENTRIES) {
            t->error = "build source exceeds the snapshot entry limit";
            ok = false;
            break;
        }
        if (exclude_name(name)) continue;
        size_t len = strlen(name), pos = prefix + (prefix != 0);
        if (depth >= BUILD_COPY_MAX_DEPTH || len >= sizeof t->path - pos || !safe_name(name)) {
            t->error = "build source contains an unsafe name or exceeds the snapshot depth limit";
            ok = false;
            break;
        }
        if (prefix) t->path[prefix] = '/';
        memcpy(t->path + pos, name, len + 1);
        /* Resolve from the pinned root, not from a readdir fd that might move.
         * O_PATH|O_NOFOLLOW can inspect a final symlink without following it. */
        int child = open_beneath(t->source, t->path, O_PATH | O_NOFOLLOW, false);
        struct stat st;
        ok = child >= 0 && fstat(child, &st) == 0;
        if (ok && (S_ISREG(st.st_mode) || S_ISDIR(st.st_mode))) {
            char absolute[PATH_MAX];
            int n = snprintf(absolute, sizeof absolute, "%s/%s", t->absolute, t->path);
            if (n < 0 || (size_t)n >= sizeof absolute) {
                t->error = "build source path exceeds the snapshot path limit";
                ok = false;
            } else if (tool_config_read_protected(absolute, child)) {
                t->error = "build source contains protected configuration or credentials";
                ok = false;
            } else if (st.st_uid != geteuid() || (st.st_mode & 07000)) {
                t->error = "build source contains unsupported ownership or permission bits";
                ok = false;
            } else if (S_ISDIR(st.st_mode)) {
                ok = (st.st_mode & 0500) == 0500 && mkdirat(dst, name, 0700) == 0;
                int sub = ok ? open_beneath(dst, name, O_RDONLY | O_DIRECTORY, false) : -1;
                ok = sub >= 0 && copy_directory(t, child, &st, sub, pos + len, depth + 1) &&
                     fchmod(sub, st.st_mode & 0777) == 0;
                if (sub >= 0) close(sub);
            } else {
                ok = copy_regular(t, child, &st, dst, name);
            }
        }
        if (child >= 0) close(child);
        t->path[prefix] = 0;
        if (!ok) break;
    }
    struct stat after;
    int named = ok ? open_beneath(t->source, prefix ? t->path : ".", O_PATH | O_DIRECTORY, false) : -1;
    ok = named >= 0 && fstat(named, &after) == 0 && unchanged(before, &after);
    if (named >= 0) close(named);
    if (closedir(dir) < 0) ok = false;
    return ok;
}

/* Cleanup owns all descendants after workers are reaped. It never follows a
 * link/mount and restricts removals to the originally allocated directory. */
static void remove_tree(int parent, const char *name, unsigned depth) {
    if (depth > 64) return;
    int fd = open_beneath(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW, false);
    if (fd < 0) {
        (void)unlinkat(parent, name, AT_REMOVEDIR); // e.g. failed, empty mkdir under an unusual umask
        return;
    }
    struct stat opened, named;
    if (fstat(fd, &opened) < 0 || opened.st_uid != geteuid() || fchmod(fd, 0700) < 0) {
        close(fd);
        return;
    }
    DIR *dir = fdopendir(fd);
    if (!dir) { close(fd); return; }
    const struct dirent *entry;
    while ((entry = readdir(dir))) {
        const char *child = entry->d_name;
        if (!strcmp(child, ".") || !strcmp(child, "..")) continue;
        struct stat st;
        if (fstatat(fd, child, &st, AT_SYMLINK_NOFOLLOW) < 0) continue;
        if (S_ISDIR(st.st_mode)) remove_tree(fd, child, depth + 1);
        else (void)unlinkat(fd, child, 0);
    }
    if (fstatat(parent, name, &named, AT_SYMLINK_NOFOLLOW) == 0 && same_inode(&opened, &named))
        (void)unlinkat(parent, name, AT_REMOVEDIR);
    closedir(dir);
}

int build_copy_workspace_fd(const build_copy *copy) { return copy ? copy->workspace : -1; }
int build_copy_baseline_fd(const build_copy *copy) { return copy ? copy->baseline : -1; }
const char *build_copy_workspace(const build_copy *copy) { return copy ? copy->path : NULL; }

void build_copy_free(build_copy *copy) {
    if (!copy) return;
    if (copy->workspace >= 0) close(copy->workspace);
    if (copy->baseline >= 0) close(copy->baseline);
    if (copy->parent >= 0) {
        struct stat opened, named;
        const char *name = copy->root + sizeof BUILD_TEMP_ROOT "/" - 1;
        remove_tree(copy->parent, "workspace", 0);
        remove_tree(copy->parent, "baseline", 0);
        if (fstat(copy->parent, &opened) == 0 &&
            fstatat(copy->tmp, name, &named, AT_SYMLINK_NOFOLLOW) == 0 && same_inode(&opened, &named))
            (void)unlinkat(copy->tmp, name, AT_REMOVEDIR);
        close(copy->parent);
    }
    if (copy->tmp >= 0) close(copy->tmp);
    free(copy);
}

static bool clone_into(int source, const char *absolute, int proc, int dest, const char **reason) {
    struct transfer t = {.source = source, .proc = proc, .absolute = absolute,
                         .error = "cannot copy build source (unsafe, unreadable or changing tree)"};
    struct stat st;
    bool ok = fstat(source, &st) == 0 && st.st_uid == geteuid() && !(st.st_mode & 07000) &&
              clock_gettime(CLOCK_MONOTONIC, &t.deadline) == 0;
    if (ok) {
        t.deadline.tv_sec += 5;
        if (tool_config_read_protected(absolute, source)) {
            t.error = "build source contains protected configuration or credentials";
            ok = false;
        } else {
            ok = copy_directory(&t, source, &st, dest, 0, 0) && !stopped(&t) &&
                 tool_child_root_valid(source, absolute);
        }
    }
    if (!ok) *reason = t.error;
    return ok;
}

/* Config guarding is shared with readers and is process state. Serialize the guard
 * initialization + copies here; launched builders themselves run concurrently. */
static pthread_mutex_t copy_mutex = PTHREAD_MUTEX_INITIALIZER;

int build_copy_create_at(int source_fd, const char *approved, build_copy **out, char *error, size_t cap) {
    if (!out) return fail(error, cap, "missing build snapshot destination");
    *out = NULL;
    int proc = proc_fd_directory();
    if (proc < 0) return fail(error, cap, "build snapshot requires a trusted proc fd view");
    char source_path[PATH_MAX];
    ssize_t n = pinned_path(proc, source_fd, source_path, sizeof source_path - 1);
    if (n <= 0 || (size_t)n >= sizeof source_path - 1 || !local_filesystem(source_fd)) {
        close(proc);
        return fail(error, cap, "build source must be on a supported local filesystem");
    }
    source_path[n] = 0;
    if ((approved && strcmp(approved, source_path)) || !tool_child_root_valid(source_fd, source_path)) {
        close(proc);
        return fail(error, cap, "approved build directory no longer matches its pin");
    }
    const char *reason = "could not allocate a private build directory";
    build_copy *copy = calloc(1, sizeof *copy);
    int base_write = -1, work_write = -1;
    if (!copy) goto done;
    copy->parent = copy->baseline = copy->workspace = -1;
    copy->tmp = open(BUILD_TEMP_ROOT, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    struct stat st, source_st;
    if (copy->tmp < 0 || fstat(copy->tmp, &st) < 0 || st.st_uid != 0 ||
        ((st.st_mode & 0022) && !(st.st_mode & S_ISVTX)) || !local_filesystem(copy->tmp) ||
        fstat(source_fd, &source_st) < 0) goto done;
    if (same_inode(&st, &source_st)) {
        reason = "the build source cannot be the whole temporary directory";
        goto done;
    }
    memcpy(copy->root, BUILD_TEMP, sizeof copy->root);
    if (!mkdtemp(copy->root)) goto done;
    const char *name = copy->root + sizeof BUILD_TEMP_ROOT "/" - 1;
    copy->parent = open_beneath(copy->tmp, name, O_PATH | O_DIRECTORY, false);
    if (copy->parent < 0) { (void)unlinkat(copy->tmp, name, AT_REMOVEDIR); goto done; }
    if (fstat(copy->parent, &st) < 0 || st.st_uid != geteuid() || (st.st_mode & 07777) != 0700 ||
        mkdirat(copy->parent, "baseline", 0700) < 0 || mkdirat(copy->parent, "workspace", 0700) < 0) goto done;
    copy->baseline = open_beneath(copy->parent, "baseline", O_PATH | O_DIRECTORY, false);
    copy->workspace = open_beneath(copy->parent, "workspace", O_PATH | O_DIRECTORY, false);
    if (copy->baseline < 0 || copy->workspace < 0) goto done;
    base_write = open_beneath(copy->baseline, ".", O_RDONLY | O_DIRECTORY, false);
    work_write = open_beneath(copy->workspace, ".", O_RDONLY | O_DIRECTORY, false);
    if (base_write < 0 || work_write < 0) goto done;
    char baseline_path[sizeof BUILD_TEMP + sizeof "/baseline"];
    snprintf(baseline_path, sizeof baseline_path, "%s/baseline", copy->root);
    snprintf(copy->path, sizeof copy->path, "%s/workspace", copy->root);
    if (pthread_mutex_lock(&copy_mutex) != 0) goto done;
    tool_config_child_protect_init();
    if (clone_into(source_fd, source_path, proc, base_write, &reason) &&
        clone_into(copy->baseline, baseline_path, proc, work_write, &reason)) {
        if (tool_child_root_valid(source_fd, source_path)) {
            *out = copy;
            copy = NULL;
        } else {
            reason = "approved build directory no longer matches its pin";
        }
    }
    (void)pthread_mutex_unlock(&copy_mutex);
done:
    if (base_write >= 0) close(base_write);
    if (work_write >= 0) close(work_write);
    close(proc);
    build_copy_free(copy);
    if (!*out) return fail(error, cap, reason);
    if (error && cap) *error = 0;
    return 0;
}

int build_copy_create(int source_fd, build_copy **out, char *error, size_t cap) {
    return build_copy_create_at(source_fd, NULL, out, error, cap);
}
