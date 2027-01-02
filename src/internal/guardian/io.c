#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

// Safe POSIX file operations that Blood's std.sys.Fs cannot express:
// 1) Component-by-component O_PATH | O_NOFOLLOW pinning + reopen + fstat
//    regular/nlink==1/dev/ino/size stability checks for Guardian policy files.
// 2) mkdir(0700) + lstat + open(O_APPEND|O_CREAT|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC,
//    0600) + fstat + single write(2) per JSONL record for escalation logging.

enum { GUARDIAN_POLICY_CAP = 256u * 1024u };

static int policy_pin(const char *path) {
    const int flags = O_PATH | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW;
    int fd = open(*path == '/' ? "/" : ".", flags | O_DIRECTORY);
    while (fd >= 0) {
        while (*path == '/') ++path;
        size_t len = strcspn(path, "/");
        if (!len || len > NAME_MAX) {
            close(fd);
            return -1;
        }
        char name[NAME_MAX + 1];
        memcpy(name, path, len);
        name[len] = '\0';
        path += len;
        int next = openat(fd, name, flags | (*path ? O_DIRECTORY : 0));
        close(fd);
        fd = next;
        if (!*path) break;
    }
    return fd;
}

static bool policy_regular(int fd, struct stat *st) {
    return fstat(fd, st) == 0 && S_ISREG(st->st_mode) && st->st_nlink == 1 && st->st_size >= 0;
}

// Returns >= 0 byte count read into `out`, -1 bad file, -2 too large (> 256 KiB).
int64_t term_guardian_read_policy_raw(const uint8_t *path_bytes, size_t path_len,
                                      uint8_t *out, size_t out_cap) {
    if (!path_bytes || !path_len || path_len >= PATH_MAX || !out || out_cap < GUARDIAN_POLICY_CAP)
        return -1;
    if (memchr(path_bytes, 0, path_len)) return -1;
    char path[PATH_MAX];
    memcpy(path, path_bytes, path_len);
    path[path_len] = '\0';

    int pin = -1, fd = -1;
    int64_t rc = -1;
    struct stat pinned, opened, after;

    pin = policy_pin(path);
    if (pin < 0 || !policy_regular(pin, &pinned)) goto done;
    if (pinned.st_size > (off_t)GUARDIAN_POLICY_CAP) {
        rc = -2;
        goto done;
    }
#ifdef __APPLE__
    fd = term_mac_reopen(pin, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#else
    char proc[64];
    snprintf(proc, sizeof proc, "/proc/self/fd/%d", pin);
    fd = open(proc, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#endif
    if (fd < 0 || !policy_regular(fd, &opened) || opened.st_dev != pinned.st_dev ||
        opened.st_ino != pinned.st_ino) goto done;

    size_t used = 0;
    uint8_t extra = 0;
    while (used <= GUARDIAN_POLICY_CAP) {
        uint8_t *dst = used < GUARDIAN_POLICY_CAP ? out + used : &extra;
        size_t want = used < GUARDIAN_POLICY_CAP ? GUARDIAN_POLICY_CAP - used : 1;
        ssize_t got = read(fd, dst, want);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) goto done;
        if (!got) break;
        used += (size_t)got;
    }
    if (used > GUARDIAN_POLICY_CAP) {
        rc = -2;
        goto done;
    }
    if (!policy_regular(fd, &after)) goto done;
    if (after.st_size > (off_t)GUARDIAN_POLICY_CAP) {
        rc = -2;
        goto done;
    }
    if ((off_t)used != pinned.st_size || after.st_size != pinned.st_size) goto done;
    rc = (int64_t)used;

done:
    if (fd >= 0) close(fd);
    if (pin >= 0) close(pin);
    return rc;
}

static bool ensure_parents(const char *path) {
    char dir[PATH_MAX];
    int n = snprintf(dir, sizeof dir, "%s", path);
    if (n < 0 || (size_t)n >= sizeof dir) return false;
    for (char *p = dir + 1; *p; ++p) {
        if (*p != '/') continue;
        *p = '\0';
        if (mkdir(dir, 0700) && errno != EEXIST) return false;
        *p = '/';
    }
    return true;
}

// Returns 0 on success, or 1..6 for create-dir/not-regular/inspect/open/write/close failure.
int32_t term_guardian_append_record(const uint8_t *path_bytes, size_t path_len,
                                    const uint8_t *line, size_t line_len) {
    if (!path_bytes || !path_len || path_len >= PATH_MAX || !line || !line_len) return 4;
    if (memchr(path_bytes, 0, path_len)) return 4;
    char path[PATH_MAX];
    memcpy(path, path_bytes, path_len);
    path[path_len] = '\0';

    if (!ensure_parents(path)) return 1;
    struct stat before, after;
    if (!lstat(path, &before)) {
        if (!S_ISREG(before.st_mode)) return 2;
    } else if (errno != ENOENT) {
        return 3;
    }
    int fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    if (fd < 0) return 4;
    int32_t rc = 0;
    if (fstat(fd, &after) || !S_ISREG(after.st_mode)) rc = 2;
    else if (write(fd, line, line_len) != (ssize_t)line_len) rc = 5;
    if (close(fd) && !rc) rc = 6;
    return rc;
}
