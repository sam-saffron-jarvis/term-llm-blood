#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/guardian/guardian.h"
#include "internal/guardian/default_policy.inc"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

#define GUARDIAN_POLICY_MAX (256u * 1024u)

static const char bad_file[] = "Guardian policy must be a readable regular file without links";
static const char too_large[] = "Guardian policy exceeds 256 KiB";
static const char bad_text[] = "Guardian policy must contain nonblank UTF-8 text without NUL bytes";
static const char no_memory[] = "Cannot allocate Guardian policy";

static int policy_pin(const char *path) {
    // Resolve each component without following symlinks. Pin the leaf before
    // checking its type so a FIFO or device is never opened for reading.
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

static bool policy_space(uint32_t cp) {
    // Unicode White_Space, independent of the process locale.
    return (cp >= 0x09 && cp <= 0x0d) || cp == 0x20 || cp == 0x85 || cp == 0xa0 ||
           cp == 0x1680 || (cp >= 0x2000 && cp <= 0x200a) || cp == 0x2028 ||
           cp == 0x2029 || cp == 0x202f || cp == 0x205f || cp == 0x3000;
}

static bool policy_text(const unsigned char *p, size_t len) {
    bool nonblank = false;
    for (size_t i = 0; i < len;) {
        uint32_t cp = p[i++], min = 0;
        size_t extra = 0;
        if (!cp) return false;
        if (cp >= 0xc2 && cp <= 0xdf) {
            cp &= 0x1f;
            min = 0x80;
            extra = 1;
        } else if (cp >= 0xe0 && cp <= 0xef) {
            cp &= 0x0f;
            min = 0x800;
            extra = 2;
        } else if (cp >= 0xf0 && cp <= 0xf4) {
            cp &= 0x07;
            min = 0x10000;
            extra = 3;
        } else if (cp >= 0x80) {
            return false;
        }
        if (extra > len - i) return false;
        while (extra--) {
            unsigned char byte = p[i++];
            if ((byte & 0xc0) != 0x80) return false;
            cp = (cp << 6) | (byte & 0x3f);
        }
        if (cp < min || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return false;
        if (!policy_space(cp)) nonblank = true;
    }
    return nonblank;
}

static const char *policy_read(int fd, off_t expected, char *buf) {
    size_t used = 0;
    // Read one byte beyond the limit to distinguish exact capacity from growth.
    while (used <= GUARDIAN_POLICY_MAX) {
        ssize_t got = read(fd, buf + used, GUARDIAN_POLICY_MAX + 1 - used);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) return bad_file;
        if (!got) break;
        used += (size_t)got;
    }
    if (used > GUARDIAN_POLICY_MAX) return too_large;
    struct stat st;
    if (!policy_regular(fd, &st)) return bad_file;
    if (st.st_size > (off_t)GUARDIAN_POLICY_MAX) return too_large;
    if ((off_t)used != expected || st.st_size != expected) return bad_file;
    if (!policy_text((const unsigned char *)buf, used)) return bad_text;
    buf[used] = '\0';
    return NULL;
}

char *guardian_policy(const char *path, const char **err) {
    const char *error = NULL;
    char *buf = NULL;
    int pin = -1, fd = -1;
    struct stat pinned, opened;
    if (!path || !*path) {
        buf = strdup(GUARDIAN_DEFAULT_POLICY);
        if (!buf) error = no_memory;
        goto done;
    }

    error = bad_file;
    pin = policy_pin(path);
    if (pin < 0 || !policy_regular(pin, &pinned)) goto done;
    if (pinned.st_size > (off_t)GUARDIAN_POLICY_MAX) {
        error = too_large;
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

    buf = malloc(GUARDIAN_POLICY_MAX + 1);
    error = buf ? policy_read(fd, pinned.st_size, buf) : no_memory;

done:
    if (fd >= 0) close(fd);
    if (pin >= 0) close(pin);
    if (err) *err = error;
    if (error) {
        free(buf);
        return NULL;
    }
    return buf;
}
