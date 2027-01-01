#define _GNU_SOURCE
#include "internal/guardian/guardian.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

// Go's FileEscalationLogger: one JSON line per classify to LLM handoff. A
// record holds transcript evidence, so it is only ever appended to a regular
// file at the configured absolute place, never through a symlink. A failure is
// reported once and never changes the review result.

static bool space(char c) { return c == ' ' || (c >= '\t' && c <= '\r'); }

// Go's guardian.fallback.log_path and GuardianEscalationLogPath. Returns false
// with an empty `out` when logging is off, and with a reason otherwise.
static bool location(const char *configured, char *out, size_t cap, const char **why) {
    const char *home = getenv("HOME");
    const char *start = configured ? configured : "";
    while (space(*start)) ++start;
    size_t n = strlen(start);
    while (n && space(start[n - 1])) --n;
    out[0] = '\0';
    *why = NULL;
    int written = 0;
    if (n == 3 && !strncasecmp(start, "off", 3)) return false;
    if (!n) {
        const char *data = getenv("XDG_DATA_HOME");
        while (data && space(*data)) ++data;
        if (data && *data == '/')
            written = snprintf(out, cap, "%s/term-llm/guardian/escalations.jsonl", data);
        else if (home && *home == '/')
            written = snprintf(out, cap, "%s/.local/share/term-llm/guardian/escalations.jsonl", home);
        else *why = "cannot determine home directory";
    } else if (*start == '~') {
        if ((n == 1 || start[1] == '/') && home && *home == '/')
            written = snprintf(out, cap, "%s%.*s", home, (int)(n - 1), start + 1);
        else *why = "cannot expand ~";
    } else if (*start == '/') {
        written = snprintf(out, cap, "%.*s", (int)n, start);
    } else {
        *why = "guardian.fallback.log_path must be absolute";
    }
    if (written < 0 || (size_t)written >= cap) *why = "path is too long";
    if (*why) out[0] = '\0';
    return !*why;
}

static bool parents(const char *path) {
    char dir[PATH_MAX];
    snprintf(dir, sizeof dir, "%s", path);
    for (char *p = dir + 1; *p; ++p) {
        if (*p != '/') continue;
        *p = '\0';
        if (mkdir(dir, 0700) && errno != EEXIST) return false;
        *p = '/';
    }
    return true;
}

static const char *append(const char *path, const char *line, size_t len) {
    if (!parents(path)) return "create directory failed";
    struct stat before, after;
    if (!lstat(path, &before)) {
        if (!S_ISREG(before.st_mode)) return "not a regular file";
    } else if (errno != ENOENT) {
        return "inspect path failed";
    }
    int fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    if (fd < 0) return "open failed";
    const char *failure = NULL;
    if (fstat(fd, &after) || !S_ISREG(after.st_mode)) failure = "not a regular file";
    // One write per record keeps concurrent appends line-intact.
    else if (write(fd, line, len) != (ssize_t)len) failure = "write failed";
    if (close(fd) && !failure) failure = "close failed";
    return failure;
}

// `fields` are the record's members after the version and timestamp. Returns
// "ok" or, the first time only, a warning to show.
char *guardian_log(const char *configured, const char *fields) {
    static bool warned;
    char path[PATH_MAX], stamp[32];
    const char *why = NULL;
    if (!location(configured, path, sizeof path, &why) && !why) return strdup("ok");
    char *line = NULL, *result = NULL;
    int len = 0;
    time_t now = time(NULL);
    struct tm utc;
    if (!why && (!gmtime_r(&now, &utc) || !strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%SZ", &utc)))
        why = "clock unavailable";
    if (!why) {
        len = asprintf(&line, "{\"schema_version\":1,\"timestamp\":\"%s\",%s}\n", stamp, fields);
        if (len < 0) return NULL;
        json_t *check = json_loadb(line, (size_t)len, JSON_REJECT_DUPLICATES, NULL);
        if (!check) why = "encode record failed";
        json_decref(check);
    }
    if (!why) why = append(path, line, (size_t)len);
    free(line);
    if (!why || warned) return strdup("ok");
    warned = true;
    if (asprintf(&result, "warning: guardian: escalation log: %s", why) < 0) return NULL;
    return result;
}
