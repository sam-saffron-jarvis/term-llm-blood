#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#if defined(O_SEARCH)
#define IMG_SAVE_DIR_ACCESS O_SEARCH
#elif defined(O_PATH)
#define IMG_SAVE_DIR_ACCESS O_PATH
#else
#define IMG_SAVE_DIR_ACCESS O_RDONLY
#endif

// Walk one component at a time: neither an existing nor a newly made
// parent can redirect the save through a symbolic link.
static int img_save_parent(char *path, int automatic, char **name) {
    const int flags = IMG_SAVE_DIR_ACCESS | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    int dir = open(*path == '/' ? "/" : ".", flags);
    if (dir < 0) return -1;

    char *part = path;
    while (*part == '/') ++part;
    for (;;) {
        char *slash = strchr(part, '/');
        if (!slash) break;
        *slash = '\0';
        int next = openat(dir, part, flags);
        if (next < 0 && errno == ENOENT && automatic &&
            (mkdirat(dir, part, 0755) == 0 || errno == EEXIST)) {
            next = openat(dir, part, flags);
        }
        close(dir);
        if (next < 0) return -1;
        dir = next;
        part = slash + 1;
        while (*part == '/') ++part;
    }
    if (faccessat(dir, ".", W_OK | X_OK, AT_EACCESS) != 0) {
        close(dir);
        return -1;
    }
    *name = part;
    return dir;
}

static uint64_t img_save_destination(int dir, const char *name, int automatic) {
    struct stat st;
    if (fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW) < 0) {
        return errno == ENOENT ? 0 : 1;
    }
    if (!S_ISREG(st.st_mode)) return 1;
    // Automatic saves never modify an occupied name. A concurrently published
    // image can briefly have two links, until its sibling temp is removed.
    if (automatic) return 2;
    return st.st_nlink == 1 ? 0 : 1;
}

static int img_save_temp(int dir, const char *name, char tmp[22]) {
    static const char hex[] = "0123456789abcdef";
    memcpy(tmp, ".img-", 5);
    tmp[21] = '\0';
    for (unsigned tries = 0; tries < 32; ++tries) {
        uint8_t random[8];
        if (getentropy(random, sizeof(random)) < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        for (size_t i = 0; i < sizeof(random); ++i) {
            tmp[5 + i * 2] = hex[random[i] >> 4];
            tmp[6 + i * 2] = hex[random[i] & 15];
        }
        if (strcmp(tmp, name) == 0) continue;
        int fd = openat(dir, tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
        if (fd >= 0 || (errno != EEXIST && errno != EINTR)) return fd;
    }
    return -1;
}

static int img_save_write(int fd, const uint8_t *data, size_t len) {
    while (len != 0) {
        size_t chunk = len > (size_t)SSIZE_MAX ? (size_t)SSIZE_MAX : len;
        ssize_t wrote = write(fd, data, chunk);
        if (wrote < 0 && errno == EINTR) continue;
        if (wrote <= 0) return -1;
        data += (size_t)wrote;
        len -= (size_t)wrote;
    }
    int synced;
    do {
        synced = fsync(fd);
    } while (synced < 0 && errno == EINTR);
    return synced;
}

uint64_t term_img_save(const uint8_t *path, size_t n, const uint8_t *data,
                       size_t len, uint64_t automatic, uint64_t check_only) {
    if (!path || n == 0 || n == SIZE_MAX || memchr(path, '\0', n) ||
        path[n - 1] == '/' || (!check_only && len != 0 && !data)) return 1;
    char *copy = malloc(n + 1);
    if (!copy) return 1;
    memcpy(copy, path, n);
    copy[n] = '\0';

    uint64_t result = 1;
    char *name = strrchr(copy, '/');
    name = name ? name + 1 : copy;
    if (strcmp(name, ".") == 0 || strcmp(name, "..") == 0) goto done;

    int dir = img_save_parent(copy, automatic != 0, &name);
    if (dir < 0) goto done;
    result = img_save_destination(dir, name, automatic != 0);
    if (check_only || result != 0) goto close_dir;

    result = 1;
    char tmp[22];
    int fd = img_save_temp(dir, name, tmp);
    if (fd < 0) goto close_dir;
    int written = img_save_write(fd, data, len);
    if (close(fd) == 0 && written == 0) {
        if (automatic) {
            // An atomic no-clobber publication, even after a stale preflight.
            if (linkat(dir, tmp, dir, name, 0) == 0) {
                result = 0;
            } else if (errno == EEXIST) {
                result = img_save_destination(dir, name, 1) == 1 ? 1 : 2;
            }
        } else if (img_save_destination(dir, name, 0) == 0 &&
                   renameat(dir, tmp, dir, name) == 0) {
            result = 0;
            goto close_dir; // rename consumed the temporary name
        }
    }
    unlinkat(dir, tmp, 0);

close_dir:
    close(dir);
done:
    free(copy);
    return result;
}
