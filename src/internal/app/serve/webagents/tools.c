#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/local_tools.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* One operator-configured, read-only scope for this serve process. There are
 * no model arguments or HTTP request paths in the launch grant. */
static int web_rootfd = -1;
static char web_root[PATH_MAX];
static unsigned web_readers;

enum { WEB_ARGS_MAX = 16 * 1024, WEB_RESULT_MAX = 48 * 1024 };

static bool wire_string(const uint8_t *raw, size_t len, size_t max) {
    return len <= max && (!len || (raw && !memchr(raw, '\0', len)));
}

static bool within(const char *path, const char *root) {
    size_t n = strlen(root);
    return !strncmp(path, root, n) && (!path[n] || path[n] == '/');
}

/* Refuse a scope that covers either the shared term-llm state tree or the
 * legacy term-llm-blood state tree (or lies inside either), including when
 * XDG introduces an existing path alias. */
static bool scope_outside_state_tree(const char *cwd, const char *name) {
    const char *xdg = getenv("XDG_DATA_HOME"), *home = getenv("HOME");
    const bool use_xdg = xdg && *xdg == '/';
    const char *base = use_xdg ? xdg : home;
    if (!base || *base != '/') return false;
    char state[PATH_MAX], prefix[PATH_MAX], physical[PATH_MAX];
    size_t len = strlen(base);
    while (len && base[len - 1] == '/') --len;
    if (len >= sizeof state) return false;
    int n = snprintf(state, sizeof state, "%.*s%s%s", (int)len, base,
                     use_xdg ? "/" : "/.local/share/", name);
    if (n <= 0 || (size_t)n >= sizeof state || strstr(state, "//") ||
        strstr(state, "/./") || strstr(state, "/../") || within(state, cwd) || within(cwd, state))
        return false;

    strcpy(prefix, state);
    size_t split = (size_t)n;
    while (!realpath(prefix, physical)) {
        if (errno != ENOENT) return false;
        // A dangling symlink may have an eventual destination elsewhere.
        struct stat st;
        if (!lstat(prefix, &st) || errno != ENOENT) return false;
        char *slash = strrchr(prefix, '/');
        if (!slash) return false;
        split = (size_t)(slash - prefix);
        if (split == 0) {
            strcpy(physical, "/");
            break;
        }
        *slash = '\0';
    }
    size_t used = strcmp(physical, "/") ? strlen(physical) : 0;
    if (used + (size_t)n - split >= sizeof physical) return false;
    strcpy(physical + used, state + split);
    return !within(physical, cwd) && !within(cwd, physical);
}

static bool scope_outside_web_state(const char *cwd) {
    return scope_outside_state_tree(cwd, "term-llm") &&
           scope_outside_state_tree(cwd, "term-llm-blood");
}

static const char *open_scope(const char *names, json_t *req, const char **err) {
    unsigned readers = tool_workspace_readers(names);
    const char *dir = tool_str(req, "dir"), *config = tool_str(req, "config");
    *err = "cannot establish the explicit web read scope";
    if (web_rootfd >= 0 || tool_child_mode() != 0 || tool_config || !readers ||
        !json_is_object(req) || json_object_size(req) != 2 || !dir || *dir != '/' || !config) return NULL;

    char cwd[PATH_MAX];
    *err = "--read-dir must equal the physical launch directory";
    if (!getcwd(cwd, sizeof cwd) || strcmp(cwd, dir)) return NULL;

    *err = "web read scope must be disjoint from private web storage";
    if (!scope_outside_web_state(cwd)) return NULL;

    int fd = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC);
    *err = "web read scope or active configuration is inaccessible or protected";
    char *path = NULL;
    if (fd >= 0 && tool_child_root_valid(fd, cwd)) {
        path = *config ? realpath(config, NULL) : strdup("");
        if (path) {
            // Reuse the native config and proxy-token inode/path guard. The
            // process owns this snapshot for the lifetime of the scope.
            tool_config = path;
            tool_config_child_protect_init();
            if (!tool_config_read_protected(cwd, fd)) {
                strcpy(web_root, cwd);
                web_readers = readers;
                web_rootfd = fd;
                return web_root;
            }
            tool_config = NULL;
        }
    }
    if (fd >= 0) close(fd);
    free(path);
    return NULL;
}

static uint64_t reply(const char *text, bool ok, uint8_t *out, size_t cap) {
    size_t n = strlen(text);
    out[0] = ok ? '+' : '-';
    if (n <= WEB_RESULT_MAX) {
        if (n >= cap) return 0;
        memcpy(out + 1, text, n);
        return n + 1;
    }
    if (!ok || WEB_RESULT_MAX >= cap) return 0;
    /* Keep the native UTF-8 result valid when the outer transport's byte cap
     * is smaller than the expanded escaped/native output. */
    static const char clipped[] = "\n[Web tool output truncated.]";
    size_t end = WEB_RESULT_MAX - (sizeof clipped - 1);
    while (end && ((unsigned char)text[end] & 0xc0) == 0x80) --end;
    memcpy(out + 1, text, end);
    memcpy(out + 1 + end, clipped, sizeof clipped - 1);
    return end + sizeof clipped;
}

/* Only reached by the native Web turn runner: `validate` never opens a tool
 * target; `execute` is dispatched only after its one-use approval decision.
 * The name and all user/provider operands are checked again before runtime
 * dispatch against the immutable native scope and original reader schema. */
uint64_t term_web_agent_tools(const uint8_t *raw_op, size_t op_len,
                        const uint8_t *raw_name, size_t name_len,
                        const uint8_t *raw_args, size_t args_len,
                        uint8_t *out, size_t cap) {
    if (!out || !cap || !wire_string(raw_op, op_len, 8) ||
        !wire_string(raw_name, name_len, 32) || !wire_string(raw_args, args_len, WEB_ARGS_MAX)) return 0;
    char op[9] = {0}, name[33] = {0};
    if (op_len) memcpy(op, raw_op, op_len);
    if (name_len) memcpy(name, raw_name, name_len);
    const char *err = "invalid web tool request", *text = NULL;
    char *owned = NULL;
    json_t *args = args_len ? json_loadb((const char *)raw_args, args_len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (!strcmp(op, "open")) {
        text = open_scope(name, args, &err);
    } else if (!strcmp(op, "validate") || !strcmp(op, "execute")) {
        if (web_rootfd < 0 || !(web_readers & tool_workspace_reader(name))) {
            err = "tool is not enabled in the web profile";
        } else if (args && workspace_tool_validate(name, args, &err)) {
            if (!strcmp(op, "validate")) {
                owned = json_dumps(args, JSON_COMPACT | JSON_ENSURE_ASCII);
                if (owned && strlen(owned) <= WEB_ARGS_MAX) text = owned;
                else err = "web tool arguments exceed the approval limit";
            } else {
                text = owned = workspace_tool_at(web_rootfd, web_root, name, args, &err);
            }
        }
    }
    uint64_t n = reply(text ? text : (err ? err : "invalid web tool request"), text != NULL, out, cap);
    free(owned);
    json_decref(args);
    return n;
}
