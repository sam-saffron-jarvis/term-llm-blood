#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <jansson.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SKILL_MANIFEST_MAX (64u * 1024u)
#define SKILL_REFERENCE_MAX (32u * 1024u)
#define SKILL_REQUEST_MAX (6u * SKILL_MANIFEST_MAX + 6u * PATH_MAX + 4096u)
#define SKILL_OPEN_DIR (O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)

static size_t reply(uint8_t *out, size_t cap, uint8_t status, const void *data, size_t len) {
    if (!out || len >= cap) return 0;
    out[0] = status;
    if (len) memcpy(out + 1, data, len);
    return len + 1;
}

static bool is_root(const char *root, const char *base, const char *suffix) {
    return base && base[0] == '/' && !strncmp(root, base, strlen(base)) &&
           !strcmp(root + strlen(base), suffix);
}

static bool user_skill_root(const char *root) {
    const char *xdg = getenv("XDG_CONFIG_HOME"), *home = getenv("HOME");
    return (xdg && xdg[0] == '/' ? is_root(root, xdg, "/term-llm/skills")
                                : is_root(root, home, "/.config/term-llm/skills")) ||
           is_root(root, home, "/.skills");
}

static bool trusted_dir(int fd, bool final) {
    struct stat st;
    if (fstat(fd, &st) || !S_ISDIR(st.st_mode)) return false;
    if (st.st_uid != geteuid() && (final || st.st_uid != 0)) return false;
    return !(st.st_mode & (S_IWGRP | S_IWOTH)) ||
           (!final && st.st_uid == 0 && (st.st_mode & S_ISVTX));
}

static int installed_root(const char *path) {
    if (!user_skill_root(path) || strlen(path) >= PATH_MAX) return -1;
    char copy[PATH_MAX];
    memcpy(copy, path, strlen(path) + 1);
    int fd = open("/", SKILL_OPEN_DIR);
    char *save = NULL;
    for (char *part = strtok_r(copy, "/", &save); fd >= 0 && part;
         part = strtok_r(NULL, "/", &save)) {
        int next = -1;
        if (strcmp(part, "..") && strcmp(part, ".") && trusted_dir(fd, false))
            next = openat(fd, part, SKILL_OPEN_DIR);
        close(fd);
        fd = next;
    }
    if (fd >= 0 && !trusted_dir(fd, true)) { close(fd); return -1; }
    return fd;
}

static bool valid_name(const char *name) {
    size_t len = strlen(name);
    if (!len || len > 64 || name[0] == '-' || name[len - 1] == '-' || strstr(name, "--")) return false;
    return name[strspn(name, "abcdefghijklmnopqrstuvwxyz0123456789-")] == '\0';
}

// Keep this boundary independent of the provider argument validator. Do not
// normalize paths, decode URL escapes, follow links, or open scripts/assets.
static bool valid_path(const char *path) {
    size_t len = strlen(path);
    if (len > 240 || strncmp(path, "references/", 11)) return false;
    const char *dot = strrchr(path, '.');
    if (!dot || (strcmp(dot, ".md") && strcmp(dot, ".txt") && strcmp(dot, ".markdown"))) return false;
    const char *part = path;
    while (*part) {
        if (*part == '.' || *part == '/') return false;
        part += strspn(part, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-");
        if (*part == '/') { ++part; continue; }
        if (*part) return false;
    }
    return true;
}

static bool trusted_file(const struct stat *st, bool reference) {
    return S_ISREG(st->st_mode) && st->st_uid == geteuid() && st->st_nlink == 1 &&
           !(st->st_mode & (S_IWGRP | S_IWOTH)) && (!reference || !(st->st_mode & 0111));
}

static bool same_file(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino && a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool snapshot(int dir, const char *name, bool reference, uint8_t *data,
                     size_t max, size_t *len, const char **err) {
    struct stat entry, start, end;
    if (fstatat(dir, name, &entry, AT_SYMLINK_NOFOLLOW) || !trusted_file(&entry, reference)) return false;
    if (entry.st_size < 0 || (uintmax_t)entry.st_size > max) {
        *err = "Skill file exceeds byte limit";
        return false;
    }
    int fd = openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC | O_NOCTTY);
    if (fd < 0) return false;
    bool ok = false;
    *len = 0;
    if (fstat(fd, &start) || !trusted_file(&start, reference) || !same_file(&entry, &start)) goto done;
    for (;;) {
        ssize_t n = read(fd, data + *len, max + 1 - *len);
        if (n == 0) break;
        if (n < 0) { if (errno == EINTR) continue; goto done; }
        *len += (size_t)n;
        if (*len > max) { *err = "Skill file exceeds byte limit"; goto done; }
    }
    ok = !fstat(fd, &end) && trusted_file(&end, reference) && same_file(&start, &end) &&
         *len == (size_t)start.st_size;
done:
    close(fd);
    return ok;
}

static bool reference_text(const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        uint8_t c = data[i];
        if ((c < 32 && c != '\t' && c != '\r' && c != '\n') || c == 127 ||
            (c == 0xc2 && i + 1 < len && data[i + 1] >= 0x80 && data[i + 1] <= 0x9f)) return false;
    }
    json_t *checked = json_stringn((const char *)data, len);
    bool ok = checked != NULL;
    json_decref(checked);
    return ok;
}

size_t term_profile_skill_read(const uint8_t *input, size_t input_len, uint8_t *out, size_t cap) {
    const char *err = "Unsafe or inaccessible installed skill reference";
    json_t *request = NULL;
    int dir = -1;
    size_t result = 0, len;
    uint8_t *data = NULL;
    if (!input || input_len > SKILL_REQUEST_MAX) goto done;
    request = json_loadb((const char *)input, input_len, JSON_REJECT_DUPLICATES, NULL);
    if (json_object_size(request) != 5) goto done;
    const char *root = json_string_value(json_object_get(request, "root"));
    const char *name = json_string_value(json_object_get(request, "name"));
    const char *path = json_string_value(json_object_get(request, "path"));
    const char *manifest_name = json_string_value(json_object_get(request, "manifest_name"));
    json_t *manifest = json_object_get(request, "manifest");
    if (!root || !name || !valid_name(name) || !path || !valid_path(path) ||
        !manifest_name || (strcmp(manifest_name, "SKILL.md") && strcmp(manifest_name, "skill.md")) ||
        !json_is_string(manifest) || json_string_length(manifest) > SKILL_MANIFEST_MAX) goto done;
    int root_fd = installed_root(root);
    if (root_fd < 0) goto done;
    dir = openat(root_fd, name, SKILL_OPEN_DIR);
    close(root_fd);
    if (dir < 0 || !trusted_dir(dir, true)) goto done;
    if (!strcmp(manifest_name, "skill.md")) {
        struct stat entry;
        if (!fstatat(dir, "SKILL.md", &entry, AT_SYMLINK_NOFOLLOW) || errno != ENOENT) goto done;
    }
    data = malloc(SKILL_MANIFEST_MAX + 1);
    if (!data) goto done;
    // Verify that the same bundle descriptor which owns the reference also
    // owns the exact approved instruction manifest, even after a rename.
    if (!snapshot(dir, manifest_name, false, data, SKILL_MANIFEST_MAX, &len, &err) ||
        len != json_string_length(manifest) || memcmp(data, json_string_value(manifest), len)) goto done;
    char copy[241];
    memcpy(copy, path, strlen(path) + 1);
    char *save = NULL, *file = strtok_r(copy, "/", &save);
    for (char *part = strtok_r(NULL, "/", &save); part; part = strtok_r(NULL, "/", &save)) {
        int next = openat(dir, file, SKILL_OPEN_DIR);
        close(dir);
        dir = next;
        if (dir < 0 || !trusted_dir(dir, true)) goto done;
        file = part;
    }
    if (!snapshot(dir, file, true, data, SKILL_REFERENCE_MAX, &len, &err)) goto done;
    if (!reference_text(data, len)) { err = "Skill reference must be safe UTF-8 text"; goto done; }
    result = reply(out, cap, '+', data, len);
done:
    if (dir >= 0) close(dir);
    free(data);
    json_decref(request);
    return result ? result : reply(out, cap, '-', err, strlen(err));
}
