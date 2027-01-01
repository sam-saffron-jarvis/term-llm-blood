#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "internal/swarm/native.h"

#include <errno.h>
#include <fcntl.h>
#include <jansson.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SW_MANIFEST_MAX (64u * 1024u)

static const char invalid_source[] =
    "Swarm manifest must use the static subset: export default followed by one strict JSON object";
static const char invalid_file[] =
    "Cannot read swarm manifest as a regular single-link file with no symlink or parent components";
static const char too_large[] = "Swarm manifest exceeds 64 KiB";

static size_t manifest_error(uint8_t *out, size_t cap, const char *message) {
    size_t len = strlen(message);
    out[0] = '-';
    if (len >= cap) return 1;
    memcpy(out + 1, message, len);
    return len + 1;
}

static int manifest_open(const uint8_t *path, size_t n) {
    if (!path || !n || path[n - 1] == '/' || memchr(path, 0, n)) return -1;

    const int dirs = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    const int file = O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC | O_NOCTTY;
    int fd = open(path[0] == '/' ? "/" : ".", dirs);
    if (fd < 0) return -1;
    size_t i = 0;
    while (i < n) {
        while (i < n && path[i] == '/') ++i;
        size_t start = i;
        while (i < n && path[i] != '/') ++i;
        size_t len = i - start;
        if (!len || len > NAME_MAX || (len == 2 && !memcmp(path + start, "..", 2))) {
            close(fd);
            return -1;
        }
        char name[NAME_MAX + 1];
        memcpy(name, path + start, len);
        name[len] = '\0';
        int next = openat(fd, name, i == n ? file : dirs);
        close(fd);
        if (next < 0) return -1;
        fd = next;
    }
    return fd;
}

static const char *manifest_read(int fd, char *bytes, size_t *size) {
    struct stat st;
    if (fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_nlink != 1 || st.st_size < 0)
        return invalid_file;
    if (st.st_size > (off_t)SW_MANIFEST_MAX) return too_large;

    size_t used = 0;
    // The extra byte detects growth after fstat without ever reading an unbounded file.
    while (used <= SW_MANIFEST_MAX) {
        ssize_t got = read(fd, bytes + used, SW_MANIFEST_MAX + 1 - used);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) return invalid_file;
        if (!got) break;
        used += (size_t)got;
    }
    if (used > SW_MANIFEST_MAX) return too_large;
    if (fstat(fd, &st) < 0 || st.st_nlink != 1) return invalid_file;
    if (st.st_size > (off_t)SW_MANIFEST_MAX) return too_large;
    *size = used;
    return NULL;
}

static int ascii_space(unsigned char ch) {
    return ch == ' ' || (ch >= '\t' && ch <= '\r');
}

static json_t *manifest_json(const char *bytes, size_t n) {
    if (memchr(bytes, 0, n)) return NULL;
    size_t start = 0;
    while (start < n && ascii_space(bytes[start])) ++start;
    if (n - start <= 6 || memcmp(bytes + start, "export", 6) ||
        !ascii_space(bytes[start + 6])) return NULL;
    start += 6;
    while (start < n && ascii_space(bytes[start])) ++start;
    if (n - start < 7 || memcmp(bytes + start, "default", 7)) return NULL;
    start += 7;
    while (start < n && ascii_space(bytes[start])) ++start;
    if (start == n || bytes[start] != '{') return NULL;

    while (n > start && ascii_space(bytes[n - 1])) --n;
    if (n > start && bytes[n - 1] == ';') --n;
    while (n > start && ascii_space(bytes[n - 1])) --n;
    if (n == start || bytes[n - 1] != '}') return NULL;

    // Only ASCII is allowed outside JSON. Jansson validates UTF-8, escapes,
    // duplicate keys (including escaped spellings), and EOF inside the slice.
    return json_loadb(bytes + start, n - start, JSON_REJECT_DUPLICATES, NULL);
}

size_t sw_manifest(const uint8_t *path, size_t path_n, uint8_t *out, size_t cap) {
    if (!out || !cap) return 0;
    int fd = manifest_open(path, path_n);
    if (fd < 0) return manifest_error(out, cap, invalid_file);
    char *bytes = malloc(SW_MANIFEST_MAX + 1);
    if (!bytes) {
        close(fd);
        return manifest_error(out, cap, "Cannot allocate swarm manifest buffer");
    }
    size_t n = 0;
    const char *error = manifest_read(fd, bytes, &n);
    close(fd);
    json_t *doc = error ? NULL : manifest_json(bytes, n);
    free(bytes);
    if (error) return manifest_error(out, cap, error);
    if (!doc) return manifest_error(out, cap, invalid_source);

    size_t dumped = json_dumpb(doc, (char *)out + 1, cap - 1, JSON_COMPACT);
    json_decref(doc);
    if (!dumped || dumped >= cap)
        return manifest_error(out, cap, "Cannot encode swarm manifest within the native response limit");
    out[0] = '+';
    return dumped + 1;
}
