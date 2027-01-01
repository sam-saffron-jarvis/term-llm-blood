#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"

#include <dirent.h>
#include <fcntl.h>
#include <fnmatch.h>
#include <limits.h>
#include <locale.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <wchar.h>
#include <wctype.h>

#define GLOB_RESULTS 200
#define GLOB_PATTERN 512
#define GLOB_EXPANSIONS 128
#define GLOB_DEPTH 64
#define GLOB_VISITS 40000
#define GLOB_OUTPUT (128 * 1024)

typedef struct {
    char *path;
    struct stat info;
} GlobEntry;

typedef struct {
    GlobEntry entries[GLOB_RESULTS];
    size_t count, visits, expanded;
    struct timespec start;
    bool limited, failed, stopped;
    char path[PATH_MAX];
} GlobWalk;

// A broker stop discards accumulated matches; native limits still truncate.
static bool stopped(GlobWalk *w) {
    if (!w->stopped) w->stopped = cm_local_stop();
    return w->stopped;
}

static bool spend(GlobWalk *w) {
    if (w->limited || w->failed || stopped(w)) return false;
    if (++w->visits > GLOB_VISITS) w->limited = true;
    if (!(w->visits % 64)) {
        struct timespec now;
        if (!clock_gettime(CLOCK_MONOTONIC, &now) && now.tv_sec - w->start.tv_sec >= 3)
            w->limited = true;
    }
    return !w->limited;
}

static void add(GlobWalk *w, const struct stat *info) {
    for (size_t i = 0; i < w->count; i++)
        if (!strcmp(w->path, w->entries[i].path)) return;
    char *copy = strdup(w->path);
    if (!copy) { w->failed = true; return; }
    w->entries[w->count++] = (GlobEntry){copy, *info};
    if (w->count == GLOB_RESULTS) w->limited = true;
}

static bool is_literal(const char *segment, char *name) {
    while (*segment) {
        if (*segment == '*' || *segment == '?' || *segment == '[') return false;
        if (*segment == '\\') segment++;
        *name++ = *segment++;
    }
    *name = '\0';
    return true;
}

static void walk(GlobWalk *, int, char **, size_t, size_t);

static void visit(GlobWalk *w, int fd, const char *name, char **next,
                  bool recursive, size_t len, size_t depth) {
    if (name[0] == '.' || !spend(w)) return;
    struct stat info;
    if (fstatat(fd, name, &info, AT_SYMLINK_NOFOLLOW) ||
        (!S_ISREG(info.st_mode) && !S_ISDIR(info.st_mode)) || stopped(w)) return;

    const bool trailing = recursive && !next[1];
    if (*next && !S_ISDIR(info.st_mode) && !trailing) return;
    size_t slash = w->path[len - 1] != '/';
    size_t n = strlen(name);
    if (len + slash + n >= sizeof w->path) { w->limited = true; return; }
    if (slash) w->path[len] = '/';
    memcpy(w->path + len + slash, name, n + 1);

    // Apply the same policy to descendants, including protected paths and
    // special filesystem mounts, rather than just approving the base path.
    const char *ignored = NULL;
    char *allowed = tool_path(w->path, false, false, &ignored);
    if (!allowed) { w->path[len] = '\0'; return; }
    free(allowed);
    if (stopped(w)) { w->path[len] = '\0'; return; }

    if (!*next || (trailing && !S_ISDIR(info.st_mode))) {
        add(w, &info);
    } else if (depth >= GLOB_DEPTH) {
        w->limited = true;
    } else {
        int child = openat(fd, name, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        if (child >= 0) {
            walk(w, child, next, len + slash + n, depth + 1);
            close(child);
        }
    }
    w->path[len] = '\0';
}

static int name_cmp(const void *a, const void *b) {
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void walk(GlobWalk *w, int fd, char **parts, size_t len, size_t depth) {
    if (!spend(w)) return;
    if (!*parts) {
        struct stat info;
        if (!fstat(fd, &info)) add(w, &info);
        return;
    }
    const char *segment = *parts;
    bool recursive = !strcmp(segment, "**");
    if (recursive) {
        // A whole ** segment can consume zero segments, or one directory
        // and remain active; a terminal ** also matches regular files.
        walk(w, fd, parts + 1, len, depth);
        if (w->limited || w->failed || stopped(w)) return;
    } else {
        char literal[GLOB_PATTERN + 1];
        if (is_literal(segment, literal)) {
            visit(w, fd, literal, parts + 1, false, len, depth);
            return;
        }
    }

    // Open a new directory description so zero-segment ** branches cannot
    // alter the read offset of any other branch.
    int scan = openat(fd, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (scan < 0) return;
    DIR *dir = fdopendir(scan);
    if (!dir) { close(scan); return; }
    char **names = NULL;
    size_t count = 0, capacity = 0;
    for (struct dirent *entry; spend(w) && (entry = readdir(dir));) {
        if (entry->d_name[0] == '.' ||
            (!recursive && fnmatch(segment, entry->d_name, 0))) continue;
        if (count == capacity) {
            size_t new_capacity = capacity ? capacity * 2 : 32;
            char **p = realloc(names, new_capacity * sizeof *p);
            if (!p) { w->failed = true; break; }
            names = p;
            capacity = new_capacity;
        }
        if (!(names[count] = strdup(entry->d_name))) { w->failed = true; break; }
        count++;
    }
    closedir(dir);
    if (count > 1 && !stopped(w)) qsort(names, count, sizeof *names, name_cmp);
    for (size_t i = 0; i < count; i++) {
        if (!w->stopped)
            visit(w, fd, names[i], recursive ? parts : parts + 1, recursive, len, depth);
        free(names[i]);
    }
    free(names);
}

// Check delimiters before expansion. Backslash escapes and bracket classes
// protect braces and commas from being interpreted as alternatives.
static const char *class_end(const char *p) {
    if (*p == '!' || *p == '^') p++;
    if (*p == ']') p++;
    while (*p && *p != ']') {
        if (*p == '\\' && !*++p) break;
        p++;
    }
    return *p == ']' ? p : NULL;
}

static bool valid_pattern(const char *p) {
    if (!strcmp(p, ".")) return true;
    if (!*p || strstr(p, "..")) return false;
    size_t braces = 0, segment = 0;
    for (const char *s = p;; s++) {
        switch (*s) {
        case '/': case '\0':
            if (!segment || (segment == 1 && s[-1] == '.')) return false;
            if (!*s) return !braces;
            segment = 0;
            continue;
        case '\\':
            if (!s[1] || s[1] == '/') return false;
            s++;
            segment++;
            break;
        case '[': {
            const char *end = class_end(s + 1);
            if (!end || memchr(s, '/', (size_t)(end - s))) return false;
            segment += (size_t)(end - s);
            s = end;
            break;
        }
        case '{': if (++braces > 16) return false; break;
        case '}': if (!braces) return false; braces--; break;
        }
        segment++;
    }
}

static void expand(GlobWalk *w, int fd, char *pattern, size_t base_len) {
    if (!spend(w)) return;
    const char *start = pattern;
    for (; *start && *start != '{'; start++) {
        if (*start == '\\') start++;
        else if (*start == '[') start = class_end(start + 1);
    }
    if (!*start) {
        if (++w->expanded > GLOB_EXPANSIONS) { w->limited = true; return; }
        if (!valid_pattern(pattern)) return;
        char *parts[GLOB_PATTERN / 2 + 2], *save = NULL;
        size_t n = 0;
        if (strcmp(pattern, ".")) {
            for (char *p = strtok_r(pattern, "/", &save); p; p = strtok_r(NULL, "/", &save)) {
                if (n && !strcmp(p, "**") && !strcmp(parts[n - 1], "**")) continue;
                parts[n++] = p;
            }
        }
        parts[n] = NULL;
        walk(w, fd, parts, base_len, 0);
        return;
    }

    size_t nesting = 0;
    const char *end = start + 1;
    for (; *end; end++) {
        if (*end == '\\') end++;
        else if (*end == '[') end = class_end(end + 1);
        else if (*end == '{') nesting++;
        else if (*end == '}') {
            if (!nesting) break;
            nesting--;
        }
    }
    const char *arm = start + 1;
    for (const char *p = arm; p <= end && !w->limited && !w->failed && !w->stopped; p++) {
        if (*p == '\\') p++;
        else if (*p == '[') p = class_end(p + 1);
        else if (*p == '{') nesting++;
        else if (p == end || (*p == ',' && !nesting)) {
            char branch[GLOB_PATTERN + 1];
            size_t prefix = (size_t)(start - pattern), len = (size_t)(p - arm);
            memcpy(branch, pattern, prefix);
            memcpy(branch + prefix, arm, len);
            strcpy(branch + prefix + len, end + 1);
            if (valid_pattern(branch)) expand(w, fd, branch, base_len);
            arm = p + 1;
        } else if (*p == '}') nesting--;
    }
}

static int entry_cmp(const void *a, const void *b) {
    const GlobEntry *x = a, *y = b;
    if (x->info.st_mtim.tv_sec != y->info.st_mtim.tv_sec)
        return x->info.st_mtim.tv_sec > y->info.st_mtim.tv_sec ? -1 : 1;
    if (x->info.st_mtim.tv_nsec != y->info.st_mtim.tv_nsec)
        return x->info.st_mtim.tv_nsec > y->info.st_mtim.tv_nsec ? -1 : 1;
    return strcmp(x->path, y->path);
}

// Canonicalization checks scope; descriptor-relative opens prevent a later
// symlink swap in any ancestor from redirecting the walk outside that scope.
static int open_base(GlobWalk *w, char *path) {
    if (stopped(w)) return -1;
    int fd = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    char *save = NULL;
    for (char *part = strtok_r(path, "/", &save); fd >= 0 && part;
         part = strtok_r(NULL, "/", &save)) {
        if (stopped(w)) { close(fd); return -1; }
        int next = openat(fd, part, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(fd);
        fd = next;
    }
    return fd;
}

static size_t display_path(char *out, const char *path) {
    size_t len = 0, left = strlen(path);
    while (left) {
        wchar_t rune;
        mbstate_t state = {0};
        size_t n = mbrtowc(&rune, path, left, &state);
        if (n > left || iswcntrl(rune) || (rune >= 0x2028 && rune <= 0x202e) ||
            (rune >= 0x2066 && rune <= 0x2069)) {
            len += (size_t)sprintf(out + len, "\\x%02x", (unsigned char)*path);
            n = 1;
        } else {
            memcpy(out + len, path, n);
            len += n;
        }
        left -= n;
        path += n;
    }
    out[len] = '\0';
    return len;
}

static char *format(GlobWalk *w) {
    if (stopped(w)) return NULL;
    if (!w->count && !w->limited) return strdup("No files matched the pattern.");
    qsort(w->entries, w->count, sizeof *w->entries, entry_cmp);
    char *result = malloc(GLOB_OUTPUT + 64);
    if (!result) return NULL;
    size_t len = 0;
    result[0] = '\0';
    for (size_t i = 0; i < w->count; i++) {
        if (stopped(w)) { free(result); return NULL; }
        const GlobEntry *e = &w->entries[i];
        char size[32], date[32] = "0000-00-00 00:00", path[4 * PATH_MAX];
        long long bytes = (long long)e->info.st_size;
        if (bytes < 1024) snprintf(size, sizeof size, "%4lldB", bytes);
        else {
            double units = (double)bytes / 1024;
            size_t exp = 0;
            while (units >= 1024 && exp < 5) { units /= 1024; exp++; }
            snprintf(size, sizeof size, "%4.0f%c", units, "KMGTPE"[exp]);
        }
        struct tm tm;
        if (localtime_r(&e->info.st_mtime, &tm))
            strftime(date, sizeof date, "%Y-%m-%d %H:%M", &tm);
        size_t path_len = display_path(path, e->path);
        if (len + path_len + 80 > GLOB_OUTPUT) { w->limited = true; break; }
        len += (size_t)sprintf(result + len, "%s[%c] %s  %s  %s", len ? "\n" : "",
                               S_ISDIR(e->info.st_mode) ? 'd' : 'f', size, date, path);
    }
    if (w->limited) {
        sprintf(result + len, "%s%s", len ? "\n\n" : "", w->count == GLOB_RESULTS
                 ? "[Results truncated at 200 files]" : "[Results truncated by search limits]");
    }
    return result;
}

TOOL_HANDLER(glob) {
    json_t *jp = json_object_get(args, "pattern"), *jb = json_object_get(args, "path");
    const char *p = json_string_value(jp), *base = json_string_value(jb);
    if (!p || json_string_length(jp) != strlen(p) || strlen(p) > GLOB_PATTERN || !valid_pattern(p)) {
        *err = "invalid glob pattern";
        return NULL;
    }
    if (jb && !json_is_null(jb) && (!base || json_string_length(jb) != strlen(base))) {
        *err = "invalid glob base path";
        return NULL;
    }
    GlobWalk w = {0};
    if (stopped(&w)) { *err = "glob stopped"; return NULL; }
    char *root = tool_path(base && *base ? base : ".", false, false, err);
    if (!root) return NULL;
    size_t len = strlen(root);
    if (!len || root[0] != '/' || len >= sizeof w.path) {
        free(root);
        *err = "invalid resolved glob base path";
        return NULL;
    }
    memcpy(w.path, root, len + 1);
    int fd = open_base(&w, root);
    free(root);
    if (fd < 0) {
        *err = stopped(&w) ? "glob stopped" : "cannot open glob base directory";
        return NULL;
    }

    locale_t locale = newlocale(LC_CTYPE_MASK, "C.UTF-8", (locale_t)0);
    locale_t prev = locale ? uselocale(locale) : (locale_t)0;
    clock_gettime(CLOCK_MONOTONIC, &w.start);
    char pattern[GLOB_PATTERN + 1];
    strcpy(pattern, p);
    expand(&w, fd, pattern, len);
    close(fd);
    char *result = w.failed ? NULL : format(&w);
    if (prev) uselocale(prev);
    if (locale) freelocale(locale);
    for (size_t i = 0; i < w.count; i++) free(w.entries[i].path);
    if (stopped(&w)) {
        free(result);
        *err = "glob stopped";
        return NULL;
    }
    if (!result) *err = "cannot allocate glob results";
    return result;
}
