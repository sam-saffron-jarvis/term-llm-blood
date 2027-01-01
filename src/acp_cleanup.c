#define _GNU_SOURCE
#include "macos/compat.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/openat2.h>
#include <stdbool.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifdef __APPLE__
#define TEMP_ROOT "/private/tmp" // /tmp is a symlink
#else
#define TEMP_ROOT "/tmp"
#endif

#define ACP_CLEANUP_DEPTH 128

static const char *root_name(const char *root) {
    static const char prefix[] = TEMP_ROOT "/tb-agy-";
    if (!root || strncmp(root, prefix, sizeof(prefix) - 1))
        return NULL;
    const char *p = root + sizeof(prefix) - 1;
    for (unsigned i = 0; i < 6; ++i, ++p) {
        if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') || (*p >= '0' && *p <= '9')))
            return NULL;
    }
    return *p == '\0' ? root + sizeof(TEMP_ROOT "/") - 1 : NULL;
}

static int open_directory(int parent, const char *name) {
    const struct open_how how = {
        .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV,
    };
    // Reject bind mounts as well as symlinks; do not weaken this on older kernels.
    return (int)syscall(SYS_openat2, parent, name, &how, sizeof(how));
}

static bool still_named(int parent, const char *name, const struct stat *opened) {
    struct stat named;
    return fstatat(parent, name, &named, AT_SYMLINK_NOFOLLOW) == 0 && S_ISDIR(named.st_mode) &&
           named.st_dev == opened->st_dev && named.st_ino == opened->st_ino;
}

static bool remove_directory(int parent, const char *name, uid_t owner, unsigned depth) {
    if (depth >= ACP_CLEANUP_DEPTH)
        return false;
    int fd = open_directory(parent, name);
    if (fd < 0)
        return false;

    struct stat opened;
    if (fstat(fd, &opened) < 0 || opened.st_uid != owner ||
        (depth == 0 && (opened.st_mode & 07777) != 0700) || !still_named(parent, name, &opened)) {
        close(fd);
        return false;
    }
    DIR *dir = fdopendir(fd);
    if (!dir) {
        close(fd);
        return false;
    }

    bool ok = true;
    for (;;) {
        errno = 0;
        const struct dirent *entry = readdir(dir);
        if (!entry) {
            if (errno)
                ok = false;
            break;
        }
        const char *child = entry->d_name;
        if (!strcmp(child, ".") || !strcmp(child, ".."))
            continue;

        struct stat st;
        if (fstatat(fd, child, &st, AT_SYMLINK_NOFOLLOW) < 0) {
            if (errno != ENOENT)
                ok = false;
        } else if (S_ISDIR(st.st_mode)) {
            if (!remove_directory(fd, child, owner, depth + 1))
                ok = false;
        } else if (unlinkat(fd, child, 0) < 0 && errno != ENOENT) {
            // No AT_REMOVEDIR: never unlink a directory that replaced a leaf.
            ok = false;
        }
    }
    if (ok)
        ok = still_named(parent, name, &opened) && unlinkat(parent, name, AT_REMOVEDIR) == 0;
    if (closedir(dir) < 0)
        ok = false;
    return ok;
}

// Pass only the current turn's mkdtemp path, after the ACP process is reaped.
// This path-only API does not establish provenance against other same-UID writers.
int acp_cleanup(const char *root) {
    const char *name = root_name(root);
    if (!name)
        return 0;
    int tmp = open(TEMP_ROOT, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (tmp < 0)
        return 0;

    struct stat st;
    bool ok = fstat(tmp, &st) == 0 && st.st_uid == 0 &&
              (!(st.st_mode & 0022) || (st.st_mode & S_ISVTX)) &&
              remove_directory(tmp, name, geteuid(), 0);
    close(tmp);
    return ok ? 1 : 0;
}
