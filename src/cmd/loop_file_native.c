#define _GNU_SOURCE
#include "macos/compat.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/magic.h>
#include <linux/openat2.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#ifndef __APPLE__
#include <sys/statfs.h>
#endif
#include <sys/syscall.h>
#include <unistd.h>

// Validate the entire relative path before resolving it: an absent prefix
// must not mask an unsafe component later in the path.
static bool loop_path_valid(const char *path)
{
    for (const char *part = path;;) {
        const char *slash = strchr(part, '/');
        size_t len = slash ? (size_t)(slash - part) : strlen(part);
        if (!len || (len == 1 && part[0] == '.') ||
            (len == 2 && part[0] == '.' && part[1] == '.')) return false;
        if (!slash) return true;
        part = slash + 1;
    }
}

static int loop_pin_at(int root, const char *relative, int flags)
{
    const struct open_how how = {
        .flags = O_PATH | O_CLOEXEC | flags,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS |
                   RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV,
    };
    // No fallback: the kernel must enforce confinement for the entire walk.
    return (int)syscall(SYS_openat2, root, relative, &how, sizeof how);
}

static bool loop_single_regular(int fd, struct stat *st)
{
    return fstat(fd, st) == 0 && S_ISREG(st->st_mode) && st->st_nlink == 1;
}

#ifdef __APPLE__
static int loop_reopen_pin(int pin)
{
    return term_mac_reopen(pin, O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
}
#else
static int loop_reopen_pin(int pin)
{
    int proc = open("/proc", O_PATH | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (proc < 0) return -1;

    // Pin the real procfs fd directory. Resolve "self" in that procfs's PID
    // namespace; the final numbered fd link is the one link we must follow.
    struct statfs fs;
    char self[64];
    const size_t capacity = sizeof self - sizeof "/fd";
    ssize_t n = fstatfs(proc, &fs) == 0 && fs.f_type == PROC_SUPER_MAGIC
        ? readlinkat(proc, "self", self, capacity) : -1;
    bool valid = n > 0 && (size_t)n < capacity;
    for (ssize_t i = 0; valid && i < n; ++i) valid = self[i] >= '0' && self[i] <= '9';
    int dir = -1;
    if (valid) {
        memcpy(self + n, "/fd", sizeof "/fd");
        dir = loop_pin_at(proc, self, O_DIRECTORY);
    }
    close(proc);
    if (dir < 0) return -1;

    char name[32];
    snprintf(name, sizeof name, "%d", pin);
    int fd = openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
    close(dir);
    return fd;
}
#endif

// The caller owns a nonnegative fd. Only ENOENT during the confined lookup
// means missing (-1); unsafe paths and all other failures return -2.
int32_t term_loop_open(const uint8_t *path, size_t path_len)
{
    char file[PATH_MAX];
    if (!path || !path_len || path_len >= sizeof file || memchr(path, 0, path_len)) return -2;
    memcpy(file, path, path_len);
    file[path_len] = '\0';
    const char *relative = file;
    if (file[0] == '.' && file[1] == '/') relative += 2;
    if (!loop_path_valid(relative)) return -2;

    int cwd = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (cwd < 0) return -2;
    int pin = loop_pin_at(cwd, relative, 0);
    int lookup_error = pin < 0 ? errno : 0;
    close(cwd);
    if (pin < 0) return lookup_error == ENOENT ? -1 : -2;

    struct stat pinned, opened;
    int fd = -1;
    if (loop_single_regular(pin, &pinned)) fd = loop_reopen_pin(pin);
    if (fd >= 0 && (!loop_single_regular(fd, &opened) ||
                    opened.st_dev != pinned.st_dev || opened.st_ino != pinned.st_ino)) {
        close(fd);
        fd = -1;
    }
    close(pin);
    return fd >= 0 ? fd : -2;
}
