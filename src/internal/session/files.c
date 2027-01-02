#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/session/db.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *const sidecar_suffixes[] = {"-journal", "-wal", "-shm"};

static bool has_suffix(const char *path, const char *suffix) {
    size_t path_len = strlen(path), suffix_len = strlen(suffix);
    return path_len >= suffix_len && strcmp(path + path_len - suffix_len, suffix) == 0;
}

static bool ascii_letter(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool is_uri(const char *path) {
    if (!ascii_letter(*path)) return false;
    const char *p = path + 1;
    while (ascii_letter(*p) || (*p >= '0' && *p <= '9') ||
           *p == '+' || *p == '-' || *p == '.') ++p;
    return *p == ':';
}

static bool session_join_path(const char *path, char joined[PATH_MAX]) {
    if (!path || !*path || strcmp(path, ":memory:") == 0 || is_uri(path)) return false;
    size_t prefix = 0;
    if (*path != '/') {
        if (!getcwd(joined, PATH_MAX)) return false;
        prefix = strlen(joined);
        if (prefix == 0 || joined[0] != '/') return false;
        if (joined[prefix - 1] != '/') {
            if (prefix >= PATH_MAX - 1) return false;
            joined[prefix++] = '/';
        }
    }
    size_t len = strlen(path);
    if (len >= PATH_MAX - prefix) return false;
    memcpy(joined + prefix, path, len + 1);
    return true;
}

static bool trusted_dir(int fd, uid_t uid, bool immediate) {
    struct stat st;
    if (fstat(fd, &st) < 0 || !S_ISDIR(st.st_mode)) return false;
    if (immediate && st.st_uid != uid) return false;
    if (st.st_uid != 0 && st.st_uid != uid) return false;
    if (!(st.st_mode & (S_IWGRP | S_IWOTH))) return true;
    return !immediate && st.st_uid == 0 && (st.st_mode & S_ISVTX);
}

// Pin the immediate parent. Walk even the components later canceled by '..',
// so lexical normalization cannot hide an unsafe directory or a symlink.
static int session_parent(char joined[PATH_MAX], char normalized[PATH_MAX],
                          uid_t uid, bool create, bool *missing_parent, const char **leaf) {
    const int flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    *missing_parent = false;
    int dir = open("/", flags);
    if (dir < 0) return -1;
    size_t used = 1;
    normalized[0] = '/';
    normalized[1] = '\0';
    for (char *part = joined + 1;;) {
        if (!trusted_dir(dir, uid, false)) break;
        char *slash = strchr(part, '/');
        if (slash) *slash = '\0';
        bool dot = strcmp(part, ".") == 0, up = strcmp(part, "..") == 0;
        if (!slash && (!*part || dot || up || !trusted_dir(dir, uid, true))) break;
        if (*part && !dot) {
            if (slash) {
                int next = openat(dir, part, flags);
                if (next < 0 && errno == ENOENT) {
                    if (!create) {
                        *missing_parent = true;
                        break;
                    }
                    if (!up && trusted_dir(dir, uid, true) &&
                        (mkdirat(dir, part, 0700) == 0 || errno == EEXIST))
                        next = openat(dir, part, flags);
                }
                if (next < 0) break;
                close(dir);
                dir = next;
            }
            if (up) {
                while (used > 1 && normalized[used - 1] != '/') --used;
                if (used > 1) --used;
                normalized[used] = '\0';
            } else {
                size_t len = strlen(part);
                if (used > 1) normalized[used++] = '/';
                // This only copies components of the already bounded joined path.
                memcpy(normalized + used, part, len + 1);
                used += len;
            }
        }
        if (!slash) {
            *leaf = part;
            return dir;
        }
        part = slash + 1;
    }
    close(dir);
    return -1;
}

static bool is_sidecar_leaf(const char *leaf) {
    size_t len = strlen(leaf);
    if (len > NAME_MAX - (sizeof("-journal") - 1)) return true;
    for (size_t i = 0; i < sizeof(sidecar_suffixes) / sizeof(sidecar_suffixes[0]); ++i) {
        if (has_suffix(leaf, sidecar_suffixes[i])) return true;
    }
    return false;
}

static bool private_file(const struct stat *st, uid_t uid) {
    return S_ISREG(st->st_mode) && st->st_uid == uid && st->st_nlink == 1 &&
           !(st->st_mode & (07777 & ~0644));
}

static bool sidecars_safe(int dir, const char *leaf, uid_t uid) {
    size_t leaf_len = strlen(leaf);
    char candidate[NAME_MAX + 1];
    for (size_t i = 0; i < sizeof(sidecar_suffixes) / sizeof(sidecar_suffixes[0]); ++i) {
        size_t s_len = strlen(sidecar_suffixes[i]);
        if (leaf_len + s_len > NAME_MAX) return false;
        memcpy(candidate, leaf, leaf_len);
        memcpy(candidate + leaf_len, sidecar_suffixes[i], s_len + 1);
        struct stat st;
        if (fstatat(dir, candidate, &st, AT_SYMLINK_NOFOLLOW) == 0) {
            if (!private_file(&st, uid)) return false;
        } else if (errno != ENOENT) {
            return false;
        }
    }
    return true;
}

static uint32_t header_u32(const unsigned char *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static bool session_header(int dir, const char *leaf, const struct stat *before, uid_t uid) {
    int fd = openat(dir, leaf, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat st;
    unsigned char header[100];
    size_t got = 0;
    if (fstat(fd, &st) == 0 && private_file(&st, uid) &&
        st.st_dev == before->st_dev && st.st_ino == before->st_ino) {
        while (got < sizeof(header)) {
            ssize_t n = pread(fd, header + got, sizeof(header) - got, (off_t)got);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            got += (size_t)n;
        }
    }
    close(fd);
    if (got != sizeof(header)) return false;
    const uint32_t version = header_u32(header + 60);
    if(!memcmp(header,"SQLite format 3",16) && version==0 && header_u32(header+68)==0 &&
       ((header[18]==1 && header[19]==1)||(header[18]==2 && header[19]==2)))return true;
    return memcmp(header, "SQLite format 3", 16) == 0 &&
           header[18] == 1 && header[19] == 1 &&
           (version == SESSION_SCHEMA_VERSION || version == SESSION_NAMED_SCHEMA_VERSION) &&
           header_u32(header + 68) == SESSION_APPLICATION_ID;
}

int session_prepare(const char *path, bool create, char **absolute, bool *created, const char **err) {
    *absolute = NULL;
    *created = false;
    *err = "session database path is unsafe or unavailable";
    char joined[PATH_MAX], normalized[PATH_MAX];
    if (!session_join_path(path, joined)) return -1;

    uid_t uid = geteuid();
    const char *leaf;
    bool missing_parent = false;
    int dir = session_parent(joined, normalized, uid, create, &missing_parent, &leaf);
    if (dir < 0) {
        if (missing_parent && !create) {
            *err = NULL;
            return 1;
        }
        return -1;
    }

    int result = -1;
    char *resolved = NULL;
    struct stat st;
    if (is_sidecar_leaf(leaf) || !sidecars_safe(dir, leaf, uid)) goto done;
    bool exists = fstatat(dir, leaf, &st, AT_SYMLINK_NOFOLLOW) == 0;
    if (exists) {
        if (!private_file(&st, uid) || st.st_size > SESSION_MAX_FILE_BYTES) goto done;
        if (!session_header(dir, leaf, &st, uid)) {
            *err = "session database has an invalid or unsupported header";
            goto done;
        }
    } else if (errno != ENOENT) {
        goto done;
    } else if (!create) {
        result = 1;
        goto done;
    }

    resolved = strdup(normalized);
    if (!resolved) goto done;
    if (!exists) {
        int fd = openat(dir, leaf, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd < 0) goto done;
        bool safe = fstat(fd, &st) == 0 && private_file(&st, uid);
        if (close(fd) < 0 || !safe) goto done;
        *created = true;
    }
    *absolute = resolved;
    resolved = NULL;
    result = 0;
done:
    if (result != -1) *err = NULL;
    free(resolved);
    close(dir);
    return result;
}
