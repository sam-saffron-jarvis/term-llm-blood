#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/mcp/mcp.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *config_home(const char **suffix) {
    const char *dir = getenv("XDG_CONFIG_HOME");
    *suffix = "/term-llm/mcp.json";
    if (dir && *dir) return dir;
    dir = getenv("HOME");
    *suffix = "/.config/term-llm/mcp.json";
    return dir && *dir ? dir : NULL;
}

char *mp_path(void) {
    const char *suffix;
    const char *dir = config_home(&suffix);
    if (!dir) return NULL;
    size_t n = strlen(dir), tail = strlen(suffix) + 1;
    while (n && dir[n - 1] == '/') --n;
    if (n > SIZE_MAX - tail) return NULL;
    char *path = malloc(n + tail);
    if (path) {
        memcpy(path, dir, n);
        memcpy(path + n, suffix, tail);
    }
    return path;
}

static bool space(unsigned char c) {
    return c == ' ' || (c >= '\t' && c <= '\r');
}

bool mp_alnum(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
           (c >= '0' && c <= '9');
}

bool mp_name_ok(const char *name) {
    size_t n = name ? strlen(name) : 0;
    if (!n || n > 64 || !mp_alnum(*name) || strstr(name, "__")) return false;
    for (size_t i = 1; i < n; ++i) {
        unsigned char c = name[i];
        if (!mp_alnum(c) && c != '_' && c != '-' && c != '.') return false;
    }
    // The provider namespace replaces dots with underscores before appending "__".
    if (n >= 6 && !strncasecmp(name, "webmcp", 6)) {
        if (n == 6) return false;
        if (name[6] == '_' || name[6] == '.') {
            if (n == 7 || name[7] == '_' || name[7] == '.') return false;
        }
    }
    return true;
}

static bool strings_only(json_t *value, bool array) {
    if (!value) return true;
    json_t *item;
    if (array) {
        if (!json_is_array(value)) return false;
        size_t i;
        json_array_foreach(value, i, item) {
            if (!json_is_string(item)) return false;
        }
    } else {
        if (!json_is_object(value)) return false;
        const char *key;
        json_object_foreach(value, key, item) {
            if (!json_is_string(item)) return false;
        }
    }
    return true;
}

static bool merge_document(json_t *out, json_t *doc, bool global, const char **err) {
    json_t *servers = json_object_get(doc, "servers");
    json_t *other = json_object_get(doc, "mcpServers");
    if (json_is_object(doc) && global && !other && (!servers || json_is_null(servers)))
        return true;
    if (!json_is_object(doc) || (other && (global || servers)) ||
        !json_is_object(servers ? servers : other)) {
        *err = "invalid MCP config servers object";
        return false;
    }
    const char *name;
    json_t *entry;
    json_object_foreach(servers ? servers : other, name, entry) {
        if (!mp_name_ok(name) || !json_is_object(entry)) {
            *err = "invalid MCP server definition";
            return false;
        }
        if (!global && (json_object_get(entry, "linked_devices") ||
                        json_object_get(entry, "linked_installer"))) {
            *err = "unsupported MCP config field";
            return false;
        }
        json_t *type = json_object_get(entry, "type");
        json_t *cmd = json_object_get(entry, "command");
        json_t *url = json_object_get(entry, "url");
        if ((type && !json_is_string(type)) || (cmd && !json_is_string(cmd)) ||
            (url && !json_is_string(url)) ||
            !strings_only(json_object_get(entry, "args"), true) ||
            !strings_only(json_object_get(entry, "env"), false) ||
            !strings_only(json_object_get(entry, "headers"), false)) {
            *err = "invalid MCP server fields";
            return false;
        }
        const char *kind = type ? json_string_value(type) : "";
        bool has_cmd = cmd && json_string_length(cmd), has_url = url && json_string_length(url);
        if ((!has_cmd && !has_url) || (has_cmd && has_url) ||
            (*kind && strcmp(kind, has_url ? "http" : "stdio"))) {
            *err = "invalid MCP server transport";
            return false;
        }
        // Go treats empty command/URL fields as absent; downstream uses presence.
        if (cmd && !has_cmd) json_object_del(entry, "command");
        if (url && !has_url) json_object_del(entry, "url");
        if (json_object_set_new(entry, "type", json_string(has_url ? "http" : "stdio")) ||
            json_object_set(out, name, entry)) {
            *err = "cannot allocate MCP config";
            return false;
        }
    }
    return true;
}

static bool parse_document(json_t *out, const char *data, size_t n, bool global,
                           const char **err) {
    json_t *doc = json_loadb(data, n, JSON_REJECT_DUPLICATES, NULL);
    if (!doc) {
        *err = "invalid MCP config JSON";
        return false;
    }
    bool ok = merge_document(out, doc, global, err);
    json_decref(doc);
    return ok;
}

static bool load_file(json_t *out, const char *path, bool global, size_t *left,
                      const char **err) {
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        if (global && errno == ENOENT) return true;
        *err = "cannot open MCP config file";
        return false;
    }
    bool ok = false;
    char *data = NULL;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) {
        *err = "MCP config must be a regular file";
        goto done;
    }
    if (st.st_size < 0 || (uintmax_t)st.st_size > *left) {
        *err = "MCP config exceeds size limit";
        goto done;
    }
    data = malloc(*left + 1);
    if (!data) {
        *err = "cannot allocate MCP config";
        goto done;
    }
    size_t count = 0;
    for (;;) {
        ssize_t n = read(fd, data + count, *left + 1 - count);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) {
            *err = "cannot read MCP config file";
            goto done;
        }
        if (!n) break;
        count += (size_t)n;
        if (count > *left) {
            *err = "MCP config exceeds size limit";
            goto done;
        }
    }
    *left -= count;
    ok = parse_document(out, data, count, global, err);
done:
    free(data);
    close(fd);
    return ok;
}

json_t *mp_config(json_t *sources, bool strict, const char **err) {
    *err = NULL;
    if (sources && !json_is_array(sources)) {
        *err = "invalid MCP config sources";
        return NULL;
    }
    json_t *out = json_object(), *global = NULL;
    if (!out) {
        *err = "cannot allocate MCP config";
        return NULL;
    }
    size_t left = MP_CAP;
    const char *suffix;
    if (!strict && config_home(&suffix)) {
        char *path = mp_path();
        global = json_object();
        if (!path || !global) {
            free(path);
            *err = "cannot allocate MCP config";
            goto fail;
        }
        bool ok = load_file(global, path, true, &left, err);
        free(path);
        if (!ok) goto fail;
    }
    size_t i;
    json_t *source;
    json_array_foreach(sources, i, source) {
        const char *p = json_string_value(source);
        size_t n = json_string_length(source);
        if (!p || !n || memchr(p, '\0', n)) {
            *err = "invalid MCP config source";
            goto fail;
        }
        if (n > MP_CAP) {
            *err = "MCP config exceeds size limit";
            goto fail;
        }
        while (n && space(*p)) { ++p; --n; }
        while (n && space(p[n - 1])) --n;
        if (!n) {
            *err = "empty MCP config source";
            goto fail;
        }
        if (*p == '{') {
            if (n > left) {
                *err = "MCP config exceeds size limit";
                goto fail;
            }
            left -= n;
            if (!parse_document(out, p, n, false, err)) goto fail;
        } else {
            char *path = strndup(p, n);
            if (!path) {
                *err = "cannot allocate MCP config";
                goto fail;
            }
            bool ok = load_file(out, path, false, &left, err);
            free(path);
            if (!ok) goto fail;
        }
    }
    const char *name;
    json_t *entry;
    json_object_foreach(global, name, entry) {
        if (json_object_get(out, name)) {
            *err = "explicit MCP config conflicts with global config; use --strict-mcp-config";
            goto fail;
        }
        if (json_object_set(out, name, entry)) {
            *err = "cannot allocate MCP config";
            goto fail;
        }
    }
    json_decref(global);
    return out;
fail:
    json_decref(global);
    json_decref(out);
    return NULL;
}

// Management uses raw snapshots, not the normalized legacy runtime config.
static const char catalog_name[] = "mcp.json";
static const char catalog_lock_name[] = "mcp.json.lock";
enum { CATALOG_IO = -1, CATALOG_INVALID = -2, CATALOG_LIMIT = -3 };

// The foreground CLI owns at most one synchronous edit transaction.
static struct {
    char *directory;
    int dir_fd, lock_fd, target_fd;
    struct stat target;
    bool ready;
} catalog = { .dir_fd = -1, .lock_fd = -1, .target_fd = -1 };

static int catalog_dir(const char *path, bool create) {
    // Relative roots are based on the caller's cwd, without parent traversal.
    if (!strncmp(path, "../", 3) || strstr(path, "/../")) {
        errno = EINVAL;
        return -1;
    }
    char *parts = strdup(path);
    if (!parts) return -1;
    const int flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    int fd = open(*path == '/' ? "/" : ".", flags);
    char *save = NULL;
    for (char *part = strtok_r(parts, "/", &save); fd >= 0 && part;
         part = strtok_r(NULL, "/", &save)) {
        int child = openat(fd, part, flags);
        if (child < 0 && errno == ENOENT && create &&
            (!mkdirat(fd, part, 0700) || errno == EEXIST)) {
            child = openat(fd, part, flags);
        }
        int error = errno;
        close(fd);
        fd = child;
        errno = error;
    }
    int error = errno;
    free(parts);
    errno = error;
    return fd;
}

static bool catalog_same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static bool catalog_same_snapshot(const struct stat *a, const struct stat *b) {
    return catalog_same_inode(a, b) && a->st_mode == b->st_mode &&
           a->st_uid == b->st_uid && a->st_gid == b->st_gid &&
           a->st_nlink == b->st_nlink && a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool catalog_owner_safe(const struct stat *st) {
    return st->st_uid == geteuid() && !(st->st_mode & (S_IWGRP | S_IWOTH));
}

static bool catalog_file_safe(const struct stat *st, bool edit) {
    return S_ISREG(st->st_mode) && (!edit || (st->st_nlink == 1 && catalog_owner_safe(st)));
}

static bool catalog_lock_current(void) {
    struct stat opened, named;
    return !fstat(catalog.lock_fd, &opened) && catalog_file_safe(&opened, true) &&
           !fstatat(catalog.dir_fd, catalog_lock_name, &named, AT_SYMLINK_NOFOLLOW) &&
           catalog_file_safe(&named, true) && catalog_same_inode(&opened, &named);
}

static bool catalog_directory_current(void) {
    int fd = catalog_dir(catalog.directory, false);
    if (fd < 0) return false;
    struct stat pinned, named;
    bool ok = !fstat(catalog.dir_fd, &pinned) && !fstat(fd, &named) &&
              catalog_owner_safe(&named) && catalog_same_inode(&pinned, &named);
    close(fd);
    return ok;
}

static bool catalog_begin(void) {
    struct stat st;
    if (fstat(catalog.dir_fd, &st) || !catalog_owner_safe(&st)) return false;
    const int flags = O_RDWR | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_NOCTTY;
    // Go uses a persistent, exclusive flock on this name. Never unlink it.
    catalog.lock_fd = openat(catalog.dir_fd, catalog_lock_name, flags | O_CREAT | O_EXCL, 0600);
    if (catalog.lock_fd < 0 && errno == EEXIST) {
        if (fstatat(catalog.dir_fd, catalog_lock_name, &st, AT_SYMLINK_NOFOLLOW) ||
            !catalog_file_safe(&st, true)) return false;
        catalog.lock_fd = openat(catalog.dir_fd, catalog_lock_name, flags);
    } else if (catalog.lock_fd >= 0 && fchmod(catalog.lock_fd, 0600)) {
        return false;
    }
    if (catalog.lock_fd < 0 || !catalog_lock_current()) return false;
    int rc;
    do { rc = flock(catalog.lock_fd, LOCK_EX); } while (rc < 0 && errno == EINTR);
    return !rc && catalog_lock_current() && catalog_directory_current();
}

int64_t term_mcp_catalog_end(void) {
    if (catalog.target_fd >= 0) close(catalog.target_fd);
    if (catalog.lock_fd >= 0) close(catalog.lock_fd); // releases the flock
    if (catalog.dir_fd >= 0) close(catalog.dir_fd);
    free(catalog.directory);
    catalog.directory = NULL;
    catalog.target_fd = catalog.lock_fd = catalog.dir_fd = -1;
    catalog.ready = false;
    return 0;
}

static int catalog_validate(const uint8_t *data, size_t len) {
    if (len > MP_CAP) return CATALOG_LIMIT;
    if (!len) return CATALOG_INVALID;
    json_t *scratch = json_object();
    if (!scratch) return CATALOG_IO;
    // Jansson rejects invalid UTF-8 and duplicate keys; merge only in scratch.
    const char *err = NULL;
    bool ok = parse_document(scratch, (const char *)data, len, true, &err);
    json_decref(scratch);
    return ok ? 0 : CATALOG_INVALID;
}

static int64_t catalog_missing(uint8_t *out, size_t cap) {
    if (cap < 2) return CATALOG_LIMIT;
    memcpy(out, "{}", 2);
    return 2;
}

static int64_t catalog_snapshot(int dir, bool edit, uint8_t *out, size_t cap) {
    struct stat named, opened, after;
    if (fstatat(dir, catalog_name, &named, AT_SYMLINK_NOFOLLOW))
        return errno == ENOENT ? catalog_missing(out, cap) : CATALOG_IO;
    if (!catalog_file_safe(&named, edit)) return CATALOG_IO;
    int fd = openat(dir, catalog_name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
    if (fd < 0) return CATALOG_IO;
    int64_t rc = CATALOG_IO;
    size_t used = 0;
    if (fstat(fd, &opened) || !catalog_same_snapshot(&named, &opened)) goto done;
    if (opened.st_size < 0 || (uintmax_t)opened.st_size > cap) {
        rc = CATALOG_LIMIT;
        goto done;
    }
    for (;;) {
        uint8_t extra;
        ssize_t n = used == cap ? read(fd, &extra, 1) : read(fd, out + used, cap - used);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) goto done;
        if (!n) break;
        if (used == cap) {
            rc = CATALOG_LIMIT;
            goto done;
        }
        used += (size_t)n;
    }
    if (fstat(fd, &after) || used != (size_t)opened.st_size ||
        !catalog_same_snapshot(&opened, &after)) goto done;
    rc = catalog_validate(out, used);
    if (!rc) {
        rc = (int64_t)used;
        if (edit) {
            catalog.target = after;
            catalog.target_fd = fd; // pin the original inode through publication
            return rc;
        }
    }
done:
    close(fd);
    return rc;
}

int64_t term_mcp_catalog_read(uint64_t edit, uint8_t *out, size_t cap) {
    if (edit > 1 || !out || (edit && catalog.dir_fd >= 0)) return CATALOG_IO;
    if (cap > MP_CAP) cap = MP_CAP;
    char *directory = mp_path();
    if (!directory) return CATALOG_IO;
    *strrchr(directory, '/') = '\0';
    int dir = catalog_dir(directory, edit != 0);
    if (dir < 0 || !edit) {
        int64_t rc = dir >= 0 ? catalog_snapshot(dir, false, out, cap) :
                     !edit && errno == ENOENT ? catalog_missing(out, cap) : CATALOG_IO;
        if (dir >= 0) close(dir);
        free(directory);
        return rc;
    }
    catalog.directory = directory;
    catalog.dir_fd = dir;
    int64_t rc = catalog_begin() ? catalog_snapshot(dir, true, out, cap) : CATALOG_IO;
    if (rc > 0) catalog.ready = true;
    else term_mcp_catalog_end();
    return rc;
}

static bool catalog_target_current(void) {
    struct stat named;
    if (fstatat(catalog.dir_fd, catalog_name, &named, AT_SYMLINK_NOFOLLOW))
        return catalog.target_fd < 0 && errno == ENOENT;
    return catalog.target_fd >= 0 && catalog_same_snapshot(&catalog.target, &named);
}

static bool catalog_write(int fd, const uint8_t *data, size_t len) {
    while (len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        data += n;
        len -= (size_t)n;
    }
    int rc;
    do { rc = fsync(fd); } while (rc < 0 && errno == EINTR);
    return rc == 0;
}

int64_t term_mcp_catalog_commit(const uint8_t *data, size_t len) {
    if (!catalog.ready) return CATALOG_IO;
    catalog.ready = false;
    if (!data) return CATALOG_IO;
    int rc = catalog_validate(data, len);
    if (rc) return rc;
    int dir = catalog.dir_fd, fd = -1;
    char temp[64];
    for (unsigned i = 0; i < 128; ++i) {
        snprintf(temp, sizeof(temp), ".mcp-blood-%ld-%u.tmp", (long)getpid(), i);
        fd = openat(dir, temp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd >= 0 || errno != EEXIST) break;
    }
    if (fd < 0) return CATALOG_IO;
    struct stat made, written, named;
    bool identified = !fstat(fd, &made);
    bool ok = identified && !fchmod(fd, 0600) && catalog_write(fd, data, len) &&
              !fstat(fd, &written) && catalog_file_safe(&written, true) &&
              (written.st_mode & 07777) == 0600;
    if (close(fd)) ok = false;
    // Cooperative writers share the flock. The checks detect observed external
    // changes, but are not a CAS against a writer ignoring that lock.
    if (ok && catalog_directory_current() && catalog_lock_current() &&
        !fstatat(dir, temp, &named, AT_SYMLINK_NOFOLLOW) &&
        catalog_same_snapshot(&written, &named) && catalog_target_current()) {
        rc = catalog.target_fd < 0 ? linkat(dir, temp, dir, catalog_name, 0) :
             renameat(dir, temp, dir, catalog_name);
    } else {
        rc = -1;
    }
    // A successful rename consumes temp; linkat publishes without overwriting.
    if (identified && !fstatat(dir, temp, &named, AT_SYMLINK_NOFOLLOW) &&
        catalog_same_inode(&made, &named)) {
        (void)unlinkat(dir, temp, 0);
    }
    if (rc) return CATALOG_IO;
    (void)fsync(dir); // publication cannot be rolled back if directory sync fails
    return 0;
}
