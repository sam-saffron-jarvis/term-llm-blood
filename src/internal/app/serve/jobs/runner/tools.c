#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/local_tools.h"

#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* One private worker, one validated named job, one read scope. This is
 * unrelated to interactive, team, or web grants; no reopening after close. */
static int rootfd = -1;
static bool opened;
static char root[PATH_MAX], config_path[PATH_MAX];
enum { ARG_LIMIT = 16 * 1024, RESULT_LIMIT = 48 * 1024 };

static bool within(const char *path, const char *base) {
    size_t n = strlen(base);
    if (n == 1 && *base == '/') return *path == '/';
    return n && !strncmp(path, base, n) && (!path[n] || path[n] == '/');
}

static bool overlap(const char *left, const char *right) {
    return within(left, right) || within(right, left);
}

static bool outside_private(const char *cwd, const char *cfg, char canonical[PATH_MAX]) {
    const char *home = getenv("HOME");
    const char *xdg = getenv("XDG_CONFIG_HOME");
    char physical[PATH_MAX];
    if (xdg && *xdg == '/' && (!realpath(xdg, physical) || !cwd || overlap(cwd, physical)))
        return false;
    return cwd && *cwd == '/' && strcmp(cwd, "/") && home && *home == '/' &&
           realpath(home, physical) && !overlap(cwd, physical) &&
           cfg && *cfg == '/' && realpath(cfg, canonical) && !within(canonical, cwd);
}

/* Invoked by the scheduler (before stripping its environment): protect the
 * directory of the actual live store even with a separate XDG_DATA_HOME. */
const char *named_job_tools_check_launch(const char *cwd, const char *cfg, const char *jobs_db) {
    char canonical[PATH_MAX], physical[PATH_MAX], store[PATH_MAX];
    if (!outside_private(cwd, cfg, canonical) || !realpath(cwd, physical) || strcmp(cwd, physical))
        return "Named job requires a dedicated physical cwd outside home and active configuration";
    if (!getcwd(physical, sizeof physical) || within(physical, cwd))
        return "Named job cwd must not contain the service working directory";
    if (!jobs_db || *jobs_db != '/' || !realpath(jobs_db, store))
        return "Cannot verify the private jobs storage location";
    char *slash = strrchr(store, '/');
    if (slash == store || !slash) return "Cannot verify the private jobs storage location";
    *slash = '\0';
    if (overlap(cwd, store)) return "Named job cwd overlaps private jobs storage";
    return NULL;
}

static bool open_scope(json_t *req) {
    const char *cwd = tool_str(req, "cwd"), *cfg = tool_str(req, "config");
    if (opened || tool_config || !json_is_object(req) || json_object_size(req) != 2 ||
        !cwd || strlen(cwd) != json_string_length(json_object_get(req, "cwd")) ||
        !cfg || strlen(cfg) != json_string_length(json_object_get(req, "config")) ||
        !getcwd(root, sizeof root) || strcmp(cwd, root) || !outside_private(root, cfg, config_path))
        return false;
    int fd = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return false;
    if (tool_child_root_valid(fd, root)) {
        tool_config = config_path;
        tool_config_child_protect_init();
        if (!tool_config_read_protected(root, fd)) {
            rootfd = fd;
            opened = true;
            return true;
        }
        tool_config = NULL;
    }
    close(fd);
    return false;
}

static uint64_t reply(const char *text, bool ok, uint8_t *out, size_t cap) {
    size_t n = strlen(text);
    out[0] = ok ? '+' : '-';
    if (n <= RESULT_LIMIT) {
        if (n >= cap) return 0;
        memcpy(out + 1, text, n);
        return n + 1;
    }
    if (!ok || RESULT_LIMIT >= cap) return 0;
    static const char clipped[] = "\n[Job read output truncated. Use start_line/end_line for pagination.]";
    size_t end = RESULT_LIMIT - (sizeof clipped - 1);
    while (end && ((unsigned char)text[end] & 0xc0) == 0x80) --end;
    memcpy(out + 1, text, end);
    memcpy(out + 1 + end, clipped, sizeof clipped - 1);
    return end + sizeof clipped;
}

uint64_t term_named_job_tools(uint64_t op, const uint8_t *raw, size_t len, uint8_t *out, size_t cap) {
    if (!out || !cap || len > ARG_LIMIT || (!raw && len) || (len && memchr(raw, 0, len))) return 0;
    if (op == 1) {
        if (len || rootfd < 0) return 0;
        close(rootfd);
        rootfd = -1;
        tool_config = NULL;
        return reply("", true, out, cap);
    }
    json_t *args = len ? json_loadb((const char *)raw, len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    const char *text = NULL, *err = "invalid job read request";
    char *owned = NULL;
    if (op == 0) {
        if (open_scope(args)) text = "";
        else err = "cannot pin the authorized job workspace";
    } else if (op == 2 || op == 3) {
        if (rootfd < 0) err = "job read scope is not open";
        else if (args && workspace_tool_validate("read_file", args, &err)) {
            if (op == 2) {
                owned = json_dumps(args, JSON_COMPACT);
                if (owned && strlen(owned) <= ARG_LIMIT) text = owned;
                else err = "job read arguments exceed the byte limit";
            } else {
                text = owned = workspace_tool_at(rootfd, root, "read_file", args, &err);
            }
        }
    }
    uint64_t n = reply(text ? text : (err ? err : "job read failed"), text != NULL, out, cap);
    free(owned);
    json_decref(args);
    return n;
}
