#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define USAGE_MAX_ENTRIES 16384
#define USAGE_DIR_FLAGS (O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
#if defined(O_PATH)
#define USAGE_SEARCH_FLAGS (O_PATH | USAGE_DIR_FLAGS)
#elif defined(O_SEARCH)
#define USAGE_SEARCH_FLAGS (O_SEARCH | USAGE_DIR_FLAGS)
#else
#define USAGE_SEARCH_FLAGS (O_RDONLY | USAGE_DIR_FLAGS)
#endif

// One private iterator per offline usage invocation. The directory stays
// pinned until close; filenames are only used relative to its descriptor.
static struct {
    int64_t handle;
    DIR *dir;
    int file;
    char **names;
    size_t count;
    size_t next;
} usage = {.file = -1};
static int64_t last_handle;

static int release_usage(void) {
    int rc = 0;
    if (usage.file >= 0 && close(usage.file) < 0) rc = -1;
    if (usage.dir && closedir(usage.dir) < 0) rc = -1;
    for (size_t i = 0; i < usage.count; ++i) free(usage.names[i]);
    free(usage.names);
    usage.handle = 0;
    usage.dir = NULL;
    usage.file = -1;
    usage.names = NULL;
    usage.count = usage.next = 0;
    return rc;
}

// Walk from root with no symlink following, including for the selected base.
// A caller-selected parent traversal is not necessary for a data directory.
static int open_base(char *path) {
    int fd = open("/", USAGE_SEARCH_FLAGS);
    if (fd < 0) return -1;
    char *part = path;
    while (*part) {
        if (*part == '/') {
            ++part;
            continue;
        }
        char *slash = strchr(part, '/');
        if (slash) *slash = '\0';
        int next = -1;
        if (strcmp(part, "..") == 0) errno = EINVAL;
        else next = openat(fd, part, USAGE_SEARCH_FLAGS);
        int err = errno;
        close(fd);
        if (next < 0) {
            errno = err;
            return -1;
        }
        fd = next;
        if (!slash) break;
        part = slash + 1;
    }
    return fd;
}

static int open_usage_dir(char *path) {
    int base = open_base(path);
    if (base < 0) return -1;
    int app = openat(base, "term-llm", USAGE_SEARCH_FLAGS);
    int err = errno;
    close(base);
    if (app < 0) {
        errno = err;
        return -1;
    }
    int dir = openat(app, "usage", O_RDONLY | USAGE_DIR_FLAGS);
    err = errno;
    close(app);
    if (dir < 0) errno = err;
    return dir;
}

static int compare_names(const void *a, const void *b) {
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static int list_usage_names(void) {
    usage.names = calloc(USAGE_MAX_ENTRIES, sizeof(*usage.names));
    if (!usage.names) return -1;
    size_t seen = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(usage.dir);
        if (!entry) {
            if (errno != 0) return -1;
            break;
        }
        const char *name = entry->d_name;
        if (strcmp(name, ".") == 0 || strcmp(name, "..") == 0) continue;
        if (++seen > USAGE_MAX_ENTRIES) return -1;
        static const char suffix[] = ".jsonl";
        size_t n = strlen(name), suffix_len = sizeof(suffix) - 1;
        if (n < suffix_len || strcmp(name + n - suffix_len, suffix) != 0) continue;
        char *copy = strdup(name);
        if (!copy) return -1;
        usage.names[usage.count++] = copy;
    }
    qsort(usage.names, usage.count, sizeof(*usage.names), compare_names);
    return 0;
}

int64_t term_usage_open(const uint8_t *base, size_t size) {
    if (usage.handle || last_handle == INT64_MAX || !base || size == 0 ||
        size == SIZE_MAX || base[0] != '/' || memchr(base, 0, size)) return -1;
    char *path = malloc(size + 1);
    if (!path) return -1;
    memcpy(path, base, size);
    path[size] = '\0';
    int fd = open_usage_dir(path);
    int err = errno;
    free(path);
    if (fd < 0) return err == ENOENT ? 0 : -1;
    usage.dir = fdopendir(fd);
    if (!usage.dir) {
        close(fd);
        return -1;
    }
    if (list_usage_names() < 0) {
        release_usage();
        return -1;
    }
    usage.handle = ++last_handle;
    return usage.handle;
}

// [0, 1, -1] represent a skipped entry, a pinned regular file, or a hard
// error. Check metadata before opening known special files, and again on the
// opened descriptor in case the entry was replaced.
static int open_usage_leaf(const char *name) {
    int dir = dirfd(usage.dir);
    struct stat before;
    if (fstatat(dir, name, &before, AT_SYMLINK_NOFOLLOW) < 0)
        return errno == ENOENT ? 0 : -1;
    if (!S_ISREG(before.st_mode) || before.st_nlink != 1) return 0;
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
    if (fd < 0) return errno == ENOENT || errno == ELOOP ? 0 : -1;
    struct stat after;
    if (fstat(fd, &after) < 0) {
        close(fd);
        return -1;
    }
    if (!S_ISREG(after.st_mode) || after.st_nlink != 1 ||
        before.st_dev != after.st_dev || before.st_ino != after.st_ino)
        return close(fd) < 0 ? -1 : 0;
    usage.file = fd;
    return 1;
}

int64_t term_usage_read(int64_t handle, uint8_t *out, size_t size) {
    if (handle <= 0 || handle != usage.handle || !out || !size || size > (size_t)SSIZE_MAX)
        return -1;
    while (usage.file < 0) {
        if (usage.next == usage.count) return 0;
        if (open_usage_leaf(usage.names[usage.next++]) < 0) return -1;
    }
    ssize_t n;
    do { n = read(usage.file, out, size); } while (n < 0 && errno == EINTR);
    if (n != 0) return n;
    int fd = usage.file;
    usage.file = -1;
    return close(fd) < 0 ? -1 : -2;
}

int32_t term_usage_close(int64_t handle) {
    if (handle <= 0 || handle != usage.handle) return -1;
    return release_usage();
}

int64_t term_usage_local_bound(int32_t days, int32_t end, uint8_t *out, size_t size) {
    if (!out || size < 10 || (end != 0 && end != 1)) return INT64_MIN;
    time_t now = time(NULL);
    struct tm local;
    if (now == (time_t)-1 || !localtime_r(&now, &local)) return INT64_MIN;
    int64_t day = (int64_t)local.tm_mday + days;
    if (day < INT_MIN || day > INT_MAX) return INT64_MIN;
    local.tm_mday = (int)day;
    local.tm_hour = end ? 23 : 0;
    local.tm_min = local.tm_sec = end ? 59 : 0;
    local.tm_isdst = -1;
    errno = 0;
    time_t bound = mktime(&local);
    if (bound == (time_t)-1 && errno != 0) return INT64_MIN;
    if (local.tm_year < -1900 || local.tm_year > 8099) return INT64_MIN;
    char label[11];
    if (snprintf(label, sizeof(label), "%04d-%02d-%02d", local.tm_year + 1900,
                 local.tm_mon + 1, local.tm_mday) != 10) return INT64_MIN;
    memcpy(out, label, 10);
    return (int64_t)bound;
}
