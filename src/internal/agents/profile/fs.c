#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <jansson.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define PROFILE_PACKET_CAP (128u * 1024u)
#define PROFILE_FILE_CAP (64u * 1024u)
#define PROFILE_ENTRY_CAP 256u

static size_t packet(uint8_t *out, size_t cap, uint8_t status,
                     const void *body, size_t len) {
    if (!out || !cap) return 0;
    if (cap > PROFILE_PACKET_CAP) cap = PROFILE_PACKET_CAP;
    if (len >= cap) {
        static const char too_big[] = "Profile response exceeds byte limit";
        status = '-';
        body = too_big;
        len = sizeof(too_big) - 1;
        if (len >= cap) len = 0;
    }
    out[0] = status;
    if (len) memcpy(out + 1, body, len);
    return len + 1;
}

static size_t error_packet(uint8_t *out, size_t cap, const char *error) {
    return packet(out, cap, '-', error, strlen(error));
}

/* Only ENOENT can permit callers to try a lower priority definition. */
static size_t lookup_error(uint8_t *out, size_t cap, int err, const char *error) {
    return err == ENOENT ? packet(out, cap, '?', NULL, 0)
                         : error_packet(out, cap, error);
}

static bool component_ok(const char *s, size_t len) {
    return len && len <= NAME_MAX && !(len == 2 && !memcmp(s, "..", 2));
}

static bool path_ok(const char *path) {
    if (!*path) return false;
    while (*path) {
        if (*path == '/') {
            ++path;
            continue;
        }
        size_t n = strcspn(path, "/");
        if (!component_ok(path, n)) return false;
        path += n;
    }
    return true;
}

static bool trusted_dir(int fd, uid_t uid, bool final) {
    struct stat st;
    if (fstat(fd, &st) < 0 || !S_ISDIR(st.st_mode)) return false;
    if (st.st_uid != uid && (final || st.st_uid != 0)) return false;
    if (!(st.st_mode & (S_IWGRP | S_IWOTH))) return true;
    // Permit sticky system ancestors such as /tmp, never sticky bundle roots.
    return !final && st.st_uid == 0 && (st.st_mode & S_ISVTX);
}

static int profile_root(const char *root, uid_t uid) {
    char path[PATH_MAX];
    size_t prefix = 0, len = strlen(root);
    if (*root != '/') {
        if (!getcwd(path, sizeof(path))) {
            // A missing CWD is not evidence that this definition is absent.
            if (errno == ENOENT) errno = EINVAL;
            return -1;
        }
        prefix = strlen(path);
        if (prefix && path[prefix - 1] != '/' && prefix < sizeof(path) - 1)
            path[prefix++] = '/';
    }
    if (len >= sizeof(path) - prefix || !path_ok(root)) {
        errno = EINVAL;
        return -1;
    }
    memcpy(path + prefix, root, len + 1);

    const int flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    int fd = open("/", flags);
    if (fd < 0) return -1;
    char *save = NULL;
    for (char *part = strtok_r(path, "/", &save); part;
         part = strtok_r(NULL, "/", &save)) {
        if (!strcmp(part, ".")) continue;
        if (!trusted_dir(fd, uid, false)) {
            close(fd);
            errno = EPERM;
            return -1;
        }
        int next = openat(fd, part, flags);
        int err = errno;
        close(fd);
        if (next < 0) {
            errno = err;
            return -1;
        }
        fd = next;
    }
    if (trusted_dir(fd, uid, true)) return fd;
    close(fd);
    errno = EPERM;
    return -1;
}

static int name_order(const void *a, const void *b) {
    const char *const *left = a;
    const char *const *right = b;
    return strcmp(*left, *right);
}

static size_t profile_list(int root, bool regular_only, uint8_t *out, size_t cap) {
    int fd = openat(root, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return error_packet(out, cap, "Cannot enumerate profile directory");
    DIR *dir = fdopendir(fd);
    if (!dir) {
        close(fd);
        return error_packet(out, cap, "Cannot enumerate profile directory");
    }
    size_t seen = 0, n = 0;
    char *names[PROFILE_ENTRY_CAP];
    const char *error = NULL;
    for (;;) {
        errno = 0;
        struct dirent *ent = readdir(dir);
        if (!ent) {
            if (errno) error = "Cannot enumerate profile directory";
            break;
        }
        if (!strcmp(ent->d_name, ".") || !strcmp(ent->d_name, "..")) continue;
        if (++seen > PROFILE_ENTRY_CAP) {
            error = "Profile directory exceeds entry limit";
            break;
        }
        struct stat st;
        if (fstatat(fd, ent->d_name, &st, AT_SYMLINK_NOFOLLOW) < 0) {
            error = "Cannot inspect profile directory entry";
            break;
        }
        if (regular_only && (!S_ISREG(st.st_mode) || st.st_uid != geteuid() ||
                             st.st_nlink != 1 || st.st_mode & (S_IWGRP | S_IWOTH))) continue;
        // Retain unsafe bundle identities so they shadow later roots. For
        // resource metadata list only regular, owner-controlled files.
        names[n] = strdup(ent->d_name);
        if (!names[n]) {
            error = "Cannot allocate profile inventory";
            break;
        }
        ++n;
    }
    closedir(dir);

    char *body = NULL;
    if (!error) {
        qsort(names, n, sizeof(names[0]), name_order);
        json_t *array = json_array();
        if (!array) error = "Cannot allocate profile inventory";
        for (size_t i = 0; !error && i < n; ++i) {
            if (json_array_append_new(array, json_string(names[i])) < 0)
                error = "Cannot encode profile inventory as UTF-8";
        }
        if (!error && !(body = json_dumps(array, JSON_COMPACT)))
            error = "Cannot encode profile inventory";
        json_decref(array);
    }
    for (size_t i = 0; i < n; ++i) free(names[i]);
    size_t used = error ? error_packet(out, cap, error)
                        : packet(out, cap, '+', body, strlen(body));
    free(body);
    return used;
}

static bool trusted_file(const struct stat *st, uid_t uid) {
    return S_ISREG(st->st_mode) && st->st_uid == uid && st->st_nlink == 1 &&
           !(st->st_mode & (S_IWGRP | S_IWOTH));
}

static size_t read_manifest(int bundle, const char *file, uid_t uid,
                            uint8_t *out, size_t cap) {
    struct stat entry, start, end;
    if (fstatat(bundle, file, &entry, AT_SYMLINK_NOFOLLOW) < 0)
        return lookup_error(out, cap, errno, "Cannot inspect profile manifest");
    if (!trusted_file(&entry, uid))
        return error_packet(out, cap, "Unsafe profile manifest (type, ownership, permissions or links)");
    int fd = openat(bundle, file, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC | O_NOCTTY);
    if (fd < 0) return error_packet(out, cap, "Cannot open profile manifest");
    const char *error = NULL;
    uint8_t *data = NULL;
    size_t len = 0;
    if (fstat(fd, &start) < 0 || !trusted_file(&start, uid) ||
        start.st_dev != entry.st_dev || start.st_ino != entry.st_ino) {
        error = "Unsafe or changed profile manifest";
    } else if (start.st_size < 0 || start.st_size > PROFILE_FILE_CAP) {
        error = "Profile manifest exceeds byte limit";
    } else if (!(data = malloc(PROFILE_FILE_CAP + 1))) {
        error = "Cannot allocate profile manifest";
    }
    while (!error) {
        ssize_t n = read(fd, data + len, PROFILE_FILE_CAP + 1 - len);
        if (n == 0) break;
        if (n < 0) {
            if (errno == EINTR) continue;
            error = "Cannot read profile manifest";
            break;
        }
        len += (size_t)n;
        if (len > PROFILE_FILE_CAP) error = "Profile manifest exceeds byte limit";
    }
    if (!error && (fstat(fd, &end) < 0 || !trusted_file(&end, uid) ||
        end.st_size != start.st_size || len != (size_t)start.st_size ||
        end.st_mtim.tv_sec != start.st_mtim.tv_sec || end.st_mtim.tv_nsec != start.st_mtim.tv_nsec ||
        end.st_ctim.tv_sec != start.st_ctim.tv_sec || end.st_ctim.tv_nsec != start.st_ctim.tv_nsec))
        error = "Profile manifest changed during read";
    close(fd);

    if (!error) {
        json_t *checked = memchr(data, '\0', len) ? NULL : json_stringn((const char *)data, len);
        if (!checked) error = "Profile manifest must be UTF-8 without NUL bytes";
        json_decref(checked);
    }
    size_t used = error ? error_packet(out, cap, error) : packet(out, cap, '+', data, len);
    free(data);
    return used;
}

static bool fixed_manifest(const char *file) {
    return !strcmp(file, "agent.yaml") || !strcmp(file, "system.md") ||
           !strcmp(file, "SKILL.md") || !strcmp(file, "skill.md");
}

static bool bundle_name_ok(const char *name) {
    return name && (!*name || (component_ok(name, strlen(name)) &&
                              !strchr(name, '/') && strcmp(name, ".")));
}

/* The context capability is only for the same installed-user root as chat.
   No config-specified search path or arbitrary input root can opt into it. */
static bool user_agent_root(const char *root) {
    const char *base = getenv("XDG_CONFIG_HOME");
    const char *suffix = "/term-llm/agents";
    if (!base || base[0] != '/') {
        base = getenv("HOME");
        suffix = "/.config/term-llm/agents";
    }
    if (!base || base[0] != '/') return false;
    size_t n = strlen(base);
    return !strncmp(root, base, n) && !strcmp(root + n, suffix);
}

/* Match before walking the filesystem; do not normalize alternate spellings. */
static const char *context_basename(const char *file) {
    if (!file || strncmp(file, "memory/", 7)) return NULL;
    const char *base = file + 7;
    if (!strcmp(base, "personality.md") || !strcmp(base, "core.md") ||
        !strcmp(base, "recent.md")) return base;
    return NULL;
}

static size_t context_read(int bundle, const char *base, uid_t uid,
                           uint8_t *out, size_t cap) {
    int memory = openat(bundle, "memory", O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (memory < 0) return lookup_error(out, cap, errno, "Unsafe or inaccessible profile memory directory");
    size_t used = trusted_dir(memory, uid, true)
        ? read_manifest(memory, base, uid, out, cap)
        : error_packet(out, cap, "Unsafe profile memory directory (ownership or permissions)");
    close(memory);
    return used;
}

/* Only zone identifiers or simple POSIX abbreviations may be used here, never
   a file path from TZ. libc is allowed to use the standard system zone data. */
static bool zone_name(const char *zone) {
    bool component = false;
    size_t n = 0;
    for (const unsigned char *p = (const unsigned char *)zone; *p; ++p) {
        if (++n > NAME_MAX) return false;
        if (*p == '/') {
            if (!component) return false;
            component = false;
        } else if ((*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z') ||
                   (*p >= '0' && *p <= '9') || *p == '_' || *p == '-' || *p == '+') {
            component = true;
        } else {
            return false;
        }
    }
    return component;
}

static size_t profile_local_facts(uint8_t *out, size_t cap) {
    static const char *const weekdays[] = {
        "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"
    };
    static const char zone_dir[] = "/usr/share/zoneinfo";
#ifdef __APPLE__
    static const char zone_prefix[] = "/var/db/timezone/zoneinfo/";
#else
    static const char zone_prefix[] = "/usr/share/zoneinfo/";
#endif
    const char *tz = getenv("TZ");
    const char *tzdir = getenv("TZDIR");
    const char *name = tz && *tz == ':' ? tz + 1 : tz;
    if ((tz && *tz && !zone_name(name)) ||
        (tzdir && *tzdir && strcmp(tzdir, zone_dir)))
        return error_packet(out, cap, "Cannot resolve local profile time from unsafe timezone settings");

    time_t now = time(NULL);
    struct tm local;
    char date[11], link[PATH_MAX];
    if (now == (time_t)-1 || !localtime_r(&now, &local) || local.tm_wday < 0 || local.tm_wday > 6 ||
        strftime(date, sizeof(date), "%Y-%m-%d", &local) != sizeof(date) - 1)
        return error_packet(out, cap, "Cannot resolve local profile date");
    if (!name) {
        ssize_t n = readlink("/etc/localtime", link, sizeof(link) - 1);
        if (n > 0 && (size_t)n < sizeof(link) - 1) {
            link[n] = '\0';
            const char *zone = link + sizeof(zone_prefix) - 1;
            if (!strncmp(link, zone_prefix, sizeof(zone_prefix) - 1) && zone_name(zone)) name = zone;
        }
    }
    if (!name || !*name) name = local.tm_zone;
    if (!name || !zone_name(name))
        return error_packet(out, cap, "Cannot resolve local profile timezone name");

    char minute[32], zone[64], start[128];
    if (!strftime(minute, sizeof(minute), "%Y-%m-%d %H:%M", &local) ||
        !strftime(zone, sizeof(zone), "%Z", &local))
        return error_packet(out, cap, "Cannot resolve local profile date");
    long offset = local.tm_gmtoff;
    char sign = offset < 0 ? '-' : '+';
    if (offset < 0) offset = -offset;
    snprintf(start, sizeof(start), "%s %s (UTC%c%02ld:%02ld)",
             minute, zone, sign, offset / 3600, (offset % 3600) / 60);
    json_t *facts = json_pack("{s:s,s:s,s:s,s:s}", "weekday", weekdays[local.tm_wday],
                              "date", date, "timezone", name, "start", start);
    char *body = facts ? json_dumps(facts, JSON_COMPACT) : NULL;
    json_decref(facts);
    if (!body) return error_packet(out, cap, "Cannot encode local profile time");
    size_t used = packet(out, cap, '+', body, strlen(body));
    free(body);
    return used;
}

/* agent.yaml include: a bundle-relative file. No "..", no absolute names and
   no symlinks at any step, so it cannot leave the bundle. */
static size_t include_read(int bundle, const char *file, uid_t uid,
                           uint8_t *out, size_t cap) {
    char path[PATH_MAX];
    size_t len = strlen(file);
    if (*file == '/' || len >= sizeof(path) || !path_ok(file))
        return error_packet(out, cap, "escapes agent directory");
    memcpy(path, file, len + 1);
    int fd = dup(bundle);
    char *save = NULL;
    char *part = strtok_r(path, "/", &save);
    while (fd >= 0 && part) {
        char *next = strtok_r(NULL, "/", &save);
        if (!strcmp(part, ".")) {
            part = next;
            continue;
        }
        if (!next) break;
        int child = openat(fd, part, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        int err = errno;
        close(fd);
        if (child < 0) return lookup_error(out, cap, err, "Unsafe or inaccessible include directory");
        fd = child;
        part = next;
        if (!trusted_dir(fd, uid, true)) {
            close(fd);
            return error_packet(out, cap, "Unsafe include directory (ownership or permissions)");
        }
    }
    if (fd < 0) return error_packet(out, cap, "Cannot open agent directory");
    size_t used = part ? read_manifest(fd, part, uid, out, cap)
                       : error_packet(out, cap, "Include is not a file");
    close(fd);
    return used;
}

static bool resource_group(const char *file) {
    return !strcmp(file, "references") || !strcmp(file, "scripts") || !strcmp(file, "assets");
}

static size_t resource_list(int bundle, const char *group, uid_t uid,
                            uint8_t *out, size_t cap) {
    int fd = openat(bundle, group, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return lookup_error(out, cap, errno, "Unsafe or inaccessible skill resource directory");
    size_t used = trusted_dir(fd, uid, true) ? profile_list(fd, true, out, cap)
        : error_packet(out, cap, "Unsafe skill resource directory");
    close(fd);
    return used;
}

// Snapshot callers keep the checked directory pinned until every declared
// source has been read. Do not resolve the skill root again for each file.
int term_profile_open_skill_bundle(const char *root, const char *name) {
    if (!root || !bundle_name_ok(name) || !*name) { errno = EINVAL; return -1; }
    uid_t uid = geteuid();
    int fd = profile_root(root, uid);
    if (fd < 0) return -1;
    int bundle = openat(fd, name, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    close(fd);
    if (bundle >= 0 && !trusted_dir(bundle, uid, true)) { close(bundle); errno = EPERM; return -1; }
    return bundle;
}

static size_t profile_access(const char *root, const char *name, const char *file,
                             bool list, bool context, bool include, bool resources,
                             uint8_t *out, size_t cap) {
    uid_t uid = geteuid();
    int fd = profile_root(root, uid);
    if (fd < 0) return lookup_error(out, cap, errno, "Unsafe or inaccessible profile root");

    if (!list && *name) {
        int bundle = openat(fd, name, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        int err = errno;
        close(fd);
        if (bundle < 0) return lookup_error(out, cap, err, "Unsafe or inaccessible profile bundle");
        fd = bundle;
        if (!trusted_dir(fd, uid, true)) {
            close(fd);
            return error_packet(out, cap, "Unsafe profile bundle (ownership or permissions)");
        }
    }
    size_t used = list ? profile_list(fd, false, out, cap)
        : resources ? resource_list(fd, file, uid, out, cap)
        : context ? context_read(fd, file, uid, out, cap)
        : include ? include_read(fd, file, uid, out, cap)
        : read_manifest(fd, file, uid, out, cap);
    close(fd);
    return used;
}

size_t term_profile_fs(const uint8_t *op, size_t op_len, const uint8_t *input,
                       size_t input_len, uint8_t *out, size_t out_cap) {
    if (!out || !out_cap) return 0;
    bool list = op && op_len == 4 && !memcmp(op, "list", 4);
    bool read = op && op_len == 4 && !memcmp(op, "read", 4);
    bool context = op && op_len == 7 && !memcmp(op, "context", 7);
    bool facts = op && op_len == 5 && !memcmp(op, "facts", 5);
    bool include = op && op_len == 7 && !memcmp(op, "include", 7);
    bool resources = op && op_len == 9 && !memcmp(op, "resources", 9);
    if (facts && input && input_len == 2 && !memcmp(input, "{}", 2))
        return profile_local_facts(out, out_cap);
    if ((!list && !read && !context && !include && !resources) || !input || input_len > PROFILE_PACKET_CAP)
        return error_packet(out, out_cap, "Invalid profile filesystem operation");
    json_t *request = json_loadb((const char *)input, input_len, JSON_REJECT_DUPLICATES, NULL);
    const char *root = json_string_value(json_object_get(request, "root"));
    const char *name = json_string_value(json_object_get(request, "bundle"));
    const char *file = json_string_value(json_object_get(request, "file"));
    if (context) file = context_basename(file);
    bool valid = root && json_object_size(request) == (list ? 1u : 3u) &&
                 (list || (bundle_name_ok(name) && file &&
                           (resources ? (*name && resource_group(file)) : include ? true :
                            context ? (*name && user_agent_root(root)) : fixed_manifest(file))));
    size_t used = valid ? profile_access(root, name, file, list, context, include, resources, out, out_cap)
                        : error_packet(out, out_cap, "Invalid profile path or manifest name");
    json_decref(request);
    return used;
}
