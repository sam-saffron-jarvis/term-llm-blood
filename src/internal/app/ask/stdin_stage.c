#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define STAGE_PREFIX "term-llm-stdin-"
#define STAGE_RANDOM_BYTES 12
#define STAGE_NAME_LEN (sizeof(STAGE_PREFIX) - 1 + STAGE_RANDOM_BYTES * 2)

static const char stage_file[] = "stdin.txt";
static const int dir_flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;

// Only the current ask turn can acquire this slot. Keep directory descriptors
// and a metadata-only file descriptor so name reuse cannot recycle our inodes.
static struct {
    int parent_fd;
    int dir_fd;
    int file_pin;
    char name[STAGE_NAME_LEN + 1];
    struct stat dir;
    struct stat file;
    bool have_file;
} stage = {.parent_fd = -1, .dir_fd = -1, .file_pin = -1};

static bool same_entry(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino &&
           (a->st_mode & S_IFMT) == (b->st_mode & S_IFMT);
}

static bool named_entry(int fd, const char *name, const struct stat *expected) {
    struct stat named;
    return fstatat(fd, name, &named, AT_SYMLINK_NOFOLLOW) == 0 &&
           same_entry(&named, expected);
}

static bool trusted_dir(int fd, uid_t owner) {
    struct stat st;
    return fstat(fd, &st) == 0 && (st.st_uid == 0 || st.st_uid == owner) &&
           (!(st.st_mode & 0022) || (st.st_mode & S_ISVTX));
}

// Reject symlinks in every component and any ancestor where another user
// could rename the next component. Sticky trusted parents (e.g. /tmp) are OK.
static int open_temp_parent(char *path, uid_t owner) {
    int fd = open("/", dir_flags);
    if (fd < 0) return -1;
    char *part = path;
    for (;;) {
        if (!trusted_dir(fd, owner)) break;
        while (*part == '/') ++part;
        if (!*part) return fd;
        char *slash = strchr(part, '/');
        if (slash) *slash = '\0';
        int next = -1;
        if (strcmp(part, "..") != 0) next = openat(fd, part, dir_flags);
        if (slash) *slash = '/';
        if (next < 0) break;
        close(fd);
        fd = next;
        if (!slash) part += strlen(part);
        else part = slash + 1;
    }
    close(fd);
    return -1;
}

static bool make_stage_dir(int parent_fd, char name[STAGE_NAME_LEN + 1]) {
    static const char hex[] = "0123456789abcdef";
    memcpy(name, STAGE_PREFIX, sizeof(STAGE_PREFIX) - 1);
    name[STAGE_NAME_LEN] = '\0';
    for (unsigned attempt = 0; attempt < 32; ++attempt) {
        uint8_t bytes[STAGE_RANDOM_BYTES];
        if (getentropy(bytes, sizeof(bytes)) < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        char *p = name + sizeof(STAGE_PREFIX) - 1;
        for (size_t i = 0; i < sizeof(bytes); ++i) {
            *p++ = hex[bytes[i] >> 4];
            *p++ = hex[bytes[i] & 15];
        }
        if (mkdirat(parent_fd, name, 0700) == 0) return true;
        if (errno != EEXIST) return false;
    }
    return false;
}

static bool write_all(int fd, const uint8_t *bytes, size_t size) {
    while (size != 0) {
        size_t chunk = size > (size_t)SSIZE_MAX ? (size_t)SSIZE_MAX : size;
        ssize_t written = write(fd, bytes, chunk);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) return false;
        bytes += (size_t)written;
        size -= (size_t)written;
    }
    return true;
}

uint64_t term_ask_stdin_cleanup(void) {
    if (stage.parent_fd < 0) return 1;

    // Do not recurse or follow names to replacement inodes. The directory FD
    // still identifies our private directory if its public name was moved.
    if (stage.have_file) {
        struct stat named;
        if (fstatat(stage.dir_fd, stage_file, &named, AT_SYMLINK_NOFOLLOW) < 0) {
            if (errno != ENOENT) return 0;
        } else if (!same_entry(&named, &stage.file) ||
                   (unlinkat(stage.dir_fd, stage_file, 0) < 0 && errno != ENOENT)) {
            return 0;
        }
        stage.have_file = false;
    }

    if (named_entry(stage.parent_fd, stage.name, &stage.dir)) {
        if (unlinkat(stage.parent_fd, stage.name, AT_REMOVEDIR) < 0) return 0;
    } else {
        // An already removed original is fine. Never remove a substitute or
        // search for a renamed original in directories we do not own.
        struct stat opened;
        if (stage.dir_fd < 0 || fstat(stage.dir_fd, &opened) < 0 || opened.st_nlink != 0)
            return 0;
    }

    if (stage.file_pin >= 0) close(stage.file_pin);
    if (stage.dir_fd >= 0) close(stage.dir_fd);
    close(stage.parent_fd);
    stage.file_pin = stage.dir_fd = stage.parent_fd = -1;
    return 1;
}

uint64_t term_ask_stdin_stage(const uint8_t *bytes, size_t size, uint8_t *out, size_t cap) {
    if (stage.parent_fd >= 0 || (!bytes && size) || !out) return 0;
    const char *temp = getenv("TMPDIR");
    if (!temp || !*temp) temp = "/tmp";
    if (*temp != '/') return 0;
#ifdef __APPLE__
    // The default TMPDIR is below /var, which is a symlink.
    char physical[PATH_MAX];
    if (strlcpy(physical, temp, sizeof(physical)) >= sizeof(physical) ||
        !term_mac_root_alias(physical, sizeof(physical))) return 0;
    temp = physical;
#endif

    char path[PATH_MAX];
    size_t len = strnlen(temp, sizeof(path));
    if (len >= sizeof(path)) return 0;
    while (len > 1 && temp[len - 1] == '/') --len;
    size_t name_at = len + (len != 1);
    size_t result_len = name_at + STAGE_NAME_LEN + sizeof(stage_file);
    if (result_len >= sizeof(path) || result_len > cap) return 0;
    memcpy(path, temp, len);
    path[len] = '\0';

    const uid_t owner = geteuid();
    int parent_fd = open_temp_parent(path, owner);
    if (parent_fd < 0) return 0;
    if (!make_stage_dir(parent_fd, stage.name)) {
        close(parent_fd);
        return 0;
    }
    stage.parent_fd = parent_fd;
    stage.dir_fd = openat(parent_fd, stage.name, dir_flags);
    struct stat opened;
    bool named = fstatat(parent_fd, stage.name, &stage.dir, AT_SYMLINK_NOFOLLOW) == 0;
    bool pinned = stage.dir_fd >= 0 && fstat(stage.dir_fd, &opened) == 0;
    // A failed open can still roll back a verified name, and a failed
    // name lookup can use the pinned directory's identity for rollback.
    if (!named && pinned) stage.dir = opened;
    if ((!named && !pinned) || !S_ISDIR(stage.dir.st_mode) || stage.dir.st_uid != owner) {
        memset(&stage.dir, 0, sizeof(stage.dir));
        goto rollback;
    }
    if (!named || !pinned || !same_entry(&opened, &stage.dir) || (opened.st_mode & 07777) != 0700)
        goto rollback;

    int fd = openat(stage.dir_fd, stage_file,
                    O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) goto rollback;
    stage.have_file = fstat(fd, &stage.file) == 0
#ifndef __APPLE__
                      || fstatat(fd, "", &stage.file, AT_EMPTY_PATH) == 0
#endif
                      ;
    bool ok = stage.have_file && S_ISREG(stage.file.st_mode) && stage.file.st_uid == owner &&
              (stage.file.st_mode & 07777) == 0600 && stage.file.st_nlink == 1;
    if (ok) {
        stage.file_pin = openat(stage.dir_fd, stage_file, O_PATH | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
        ok = stage.file_pin >= 0 && fstat(stage.file_pin, &opened) == 0 &&
             same_entry(&opened, &stage.file) && write_all(fd, bytes, size);
    }
    // Never retry close: the descriptor may already have been released.
    if (close(fd) < 0) ok = false;
    if (!ok || !named_entry(stage.dir_fd, stage_file, &stage.file) ||
        !named_entry(parent_fd, stage.name, &stage.dir)) goto rollback;

    if (len != 1) path[len] = '/';
    memcpy(path + name_at, stage.name, STAGE_NAME_LEN);
    path[name_at + STAGE_NAME_LEN] = '/';
    memcpy(path + name_at + STAGE_NAME_LEN + 1, stage_file, sizeof(stage_file) - 1);
    memcpy(out, path, result_len);
    return (uint64_t)result_len;

rollback:
    (void)term_ask_stdin_cleanup();
    return 0;
}
