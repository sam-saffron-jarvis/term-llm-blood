#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/config/scalar.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

#define CONFIG_SCALAR_PATH_CAP 4096
#define CONFIG_SCALAR_COMPONENT_CAP 255
#define CONFIG_SCALAR_MAX_COMPONENTS 128

static const int dir_flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
static const int read_flags = O_RDONLY | O_NONBLOCK | O_NOCTTY | O_NOFOLLOW | O_CLOEXEC;

struct config_scalar_file {
    char path[CONFIG_SCALAR_PATH_CAP];
    const char *leaf;
    int dir, original;
    bool writable;
    uid_t uid;
    struct stat snapshot;
    char *data;
    size_t len;
};

/* Validate the entire path before creating any directory. Relative overrides
 * are resolved from the physical cwd, so they receive the same ancestor checks. */
static const char *absolute_path(const char *path, char dest[CONFIG_SCALAR_PATH_CAP]) {
    size_t n = strnlen(path, CONFIG_SCALAR_PATH_CAP);
    if (!n || n == CONFIG_SCALAR_PATH_CAP || path[n - 1] == '/') return NULL;

    char absolute[CONFIG_SCALAR_PATH_CAP];
    if (*path != '/') {
        if (!getcwd(absolute, sizeof absolute) || absolute[0] != '/') return NULL;
        size_t cwd = strlen(absolute);
        if (cwd + 1 + n >= sizeof absolute) return NULL;
        absolute[cwd++] = '/';
        memcpy(absolute + cwd, path, n + 1);
        path = absolute;
    }

    char *out = dest;
    const char *leaf = NULL;
    unsigned count = 0;
    while (*path) {
        while (*path == '/') ++path;
        const char *part = path;
        while (*path && *path != '/') ++path;
        size_t size = (size_t)(path - part);
        if (!size) break;
        if (++count > CONFIG_SCALAR_MAX_COMPONENTS || size > CONFIG_SCALAR_COMPONENT_CAP) return NULL;
        if (size == 1 && part[0] == '.') {
            if (!*path) return NULL;
            continue;
        }
        if (size == 2 && part[0] == '.' && part[1] == '.') return NULL;
        *out++ = '/';
        leaf = out;
        memcpy(out, part, size);
        out += size;
    }
    *out = '\0';
    return leaf;
}

static bool safe_directory(int fd, uid_t uid, bool final_parent) {
    struct stat st;
    if (fstat(fd, &st) || !S_ISDIR(st.st_mode) || (st.st_uid != uid && st.st_uid != 0))
        return false;
    // A root-owned sticky ancestor such as /tmp cannot have its trusted
    // child entries renamed by other users. Never store config directly there.
    return !(st.st_mode & (S_IWGRP | S_IWOTH)) ||
           (!final_parent && st.st_uid == 0 && (st.st_mode & S_ISVTX));
}

static int open_parent(const config_scalar_file *file, bool create) {
    int fd = open("/", dir_flags);
    if (fd < 0) return -1;
    for (const char *part = file->path + 1;;) {
        if (!safe_directory(fd, file->uid, part == file->leaf)) {
            close(fd);
            errno = EPERM;
            return -1;
        }
        if (part == file->leaf) return fd;
        const char *slash = strchr(part, '/');
        char name[CONFIG_SCALAR_COMPONENT_CAP + 1];
        size_t n = (size_t)(slash - part);
        memcpy(name, part, n);
        name[n] = '\0';

        int child = openat(fd, name, dir_flags);
        if (child < 0 && errno == ENOENT && create &&
            (!mkdirat(fd, name, 0700) || errno == EEXIST))
            child = openat(fd, name, dir_flags);
        int error = errno;
        close(fd);
        if (child < 0) {
            errno = error;
            return -1;
        }
        fd = child;
        part = slash + 1;
    }
}

static bool same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static bool same_snapshot(const struct stat *a, const struct stat *b) {
    return same_inode(a, b) && a->st_mode == b->st_mode && a->st_uid == b->st_uid &&
           a->st_gid == b->st_gid && a->st_nlink == b->st_nlink && a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool safe_leaf(const struct stat *st, uid_t uid) {
    return S_ISREG(st->st_mode) && st->st_uid == uid && st->st_nlink == 1 &&
           !(st->st_mode & (S_IWGRP | S_IWOTH)) && st->st_size >= 0 &&
           (uintmax_t)st->st_size <= CONFIG_SCALAR_LIMIT;
}

/* Resolve a default candidate without opening its contents or creating a
 * directory. In particular, a dangling link must never trigger fallback. */
uint64_t term_config_scalar_candidate(const uint8_t *path, size_t n) {
    char input[CONFIG_SCALAR_PATH_CAP];
    if (!path || !n || n >= sizeof input || memchr(path, '\0', n)) return 2;
    memcpy(input, path, n);
    input[n] = '\0';

    config_scalar_file file = { .uid = geteuid() };
    file.leaf = absolute_path(input, file.path);
    if (!file.leaf) return 2;
    int parent = open_parent(&file, false);
    if (parent < 0) return errno == ENOENT ? 0 : 2;

    struct stat st;
    uint64_t result;
    if (!fstatat(parent, file.leaf, &st, AT_SYMLINK_NOFOLLOW))
        result = safe_leaf(&st, file.uid) ? 1 : 2;
    else
        result = errno == ENOENT ? 0 : 2;
    close(parent);
    return result;
}

static bool current_leaf(const config_scalar_file *file) {
    struct stat st;
    if (fstatat(file->dir, file->leaf, &st, AT_SYMLINK_NOFOLLOW))
        return file->original < 0 && errno == ENOENT;
    return file->original >= 0 && same_snapshot(&file->snapshot, &st);
}

static bool current_parent(const config_scalar_file *file) {
    int fd = open_parent(file, false);
    if (fd < 0) return false;
    struct stat current, original;
    bool ok = !fstat(fd, &current) && !fstat(file->dir, &original) &&
              same_inode(&current, &original);
    close(fd);
    return ok;
}

static ssize_t read_at(int fd, char *data, size_t len, size_t offset) {
    ssize_t n;
    do { n = pread(fd, data, len, (off_t)offset); } while (n < 0 && errno == EINTR);
    return n;
}

static bool read_snapshot(config_scalar_file *file, bool compare) {
    struct stat st;
    if (fstat(file->original, &st) || !same_snapshot(&file->snapshot, &st)) return false;
    char buffer[8192];
    size_t used = 0;
    while (used < file->len) {
        size_t amount = file->len - used;
        if (amount > sizeof buffer) amount = sizeof buffer;
        char *dest = compare ? buffer : file->data + used;
        ssize_t n = read_at(file->original, dest, amount, used);
        if (n <= 0 || (compare && memcmp(buffer, file->data + used, (size_t)n))) return false;
        used += (size_t)n;
    }
    return read_at(file->original, buffer, 1, used) == 0 &&
           !fstat(file->original, &st) && same_snapshot(&file->snapshot, &st);
}

void config_scalar_end(config_scalar_file *file) {
    if (!file) return;
    if (file->original >= 0) close(file->original);
    if (file->dir >= 0) close(file->dir);
    free(file->data);
    free(file);
}

config_scalar_file *config_scalar_begin(const char *path, bool write_mode, const char **data, size_t *len) {
    if (!path || !data || !len) return NULL;
    config_scalar_file *file = calloc(1, sizeof *file);
    if (!file) return NULL;
    file->dir = file->original = -1;
    file->uid = geteuid();
    file->writable = write_mode;
    file->leaf = absolute_path(path, file->path);
    if (!file->leaf) goto fail;

    int parent = open_parent(file, write_mode);
    if (parent < 0) goto fail;
    if (write_mode) {
        file->dir = openat(parent, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(parent);
        if (file->dir < 0) goto fail;
        int rc;
        do { rc = flock(file->dir, LOCK_EX); } while (rc < 0 && errno == EINTR);
        if (rc || !current_parent(file)) goto fail;
    } else {
        file->dir = parent;
    }

    if (!fstatat(file->dir, file->leaf, &file->snapshot, AT_SYMLINK_NOFOLLOW)) {
        if (!safe_leaf(&file->snapshot, file->uid)) goto fail;
        file->original = openat(file->dir, file->leaf, read_flags);
        if (file->original < 0) goto fail;
        file->len = (size_t)file->snapshot.st_size;
    } else if (!write_mode || errno != ENOENT) {
        goto fail;
    }

    file->data = malloc(file->len + 1);
    if (!file->data || (file->original >= 0 && !read_snapshot(file, false)) ||
        !current_leaf(file) || (!write_mode && !current_parent(file))) goto fail;
    file->data[file->len] = '\0';
    *data = file->data;
    *len = file->len;
    return file;
fail:
    config_scalar_end(file);
    return NULL;
}

static int create_temp(int dir, char name[42]) {
    static const char hex[] = "0123456789abcdef";
    memcpy(name, ".cfg-tmp-", 9);
    for (unsigned attempt = 0; attempt < 8; ++attempt) {
        unsigned char random[16];
        ssize_t n;
        do { n = getrandom(random, sizeof random, GRND_NONBLOCK); } while (n < 0 && errno == EINTR);
        if (n != (ssize_t)sizeof random) return -1;
        for (size_t i = 0; i < sizeof random; ++i) {
            name[9 + 2 * i] = hex[random[i] >> 4];
            name[10 + 2 * i] = hex[random[i] & 15u];
        }
        name[41] = '\0';
        int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd >= 0 || errno != EEXIST) return fd;
    }
    return -1;
}

static bool write_all(int fd, const char *data, size_t len) {
    while (len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        data += n;
        len -= (size_t)n;
    }
    return true;
}

bool config_scalar_commit(config_scalar_file *file, const char *data, size_t len) {
    if (!file || !file->writable || !data || len > CONFIG_SCALAR_LIMIT) return false;
    char name[42];
    int fd = create_temp(file->dir, name);
    if (fd < 0) return false;
    struct stat temp, named;
    bool ok = !fchmod(fd, 0600) && write_all(fd, data, len) && !fsync(fd) &&
              current_parent(file) && (file->original < 0 || read_snapshot(file, true)) &&
              !fstat(fd, &temp) && !fstatat(file->dir, name, &named, AT_SYMLINK_NOFOLLOW) &&
              safe_leaf(&temp, file->uid) && (temp.st_mode & 07777) == 0600 &&
              (size_t)temp.st_size == len && same_snapshot(&temp, &named) && current_leaf(file);
    if (ok) {
        // Directory locking covers cooperating writers. For an existing file
        // Linux has no conditional rename by inode; recheck immediately above.
        ok = renameat2(file->dir, name, file->dir, file->leaf,
                       file->original < 0 ? RENAME_NOREPLACE : 0u) == 0;
    }
    if (!ok) {
        if (!fstat(fd, &temp) && !fstatat(file->dir, name, &named, AT_SYMLINK_NOFOLLOW) &&
            same_inode(&temp, &named))
            unlinkat(file->dir, name, 0);
    } else {
        // The rename is already committed. A directory sync failure cannot be
        // reported as a failed edit without misrepresenting the result.
        file->writable = false;
        (void)fsync(file->dir);
    }
    close(fd);
    return ok;
}
