#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/local_tools.h"
#include "internal/swarm/native.h"
#include "internal/codemode/code.h"
#include "vendor/quickjs/quickjs.h"

#include <dirent.h>
#include <fcntl.h>
#include <fnmatch.h>
#include <limits.h>
#include <linux/openat2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { WORKSPACE_DEPTH = 32, WORKSPACE_VISITS = 8192, WORKSPACE_GLOB_MAX = 200,
       WORKSPACE_PATTERN = 512, WORKSPACE_GREP_PATTERN = 1024, WORKSPACE_DISPLAY = 48 * 1024,
       WORKSPACE_FILE_MAX = 256 * 1024, WORKSPACE_SEARCH_BYTES = 4 * 1024 * 1024,
       WORKSPACE_ROW_TEXT = 2048, WORKSPACE_ARGS_MAX = 16 * 1024 };

static const char *const bad_path = "workspace path must be relative, without hidden or traversal components";
static const char *const bad_root = "workspace scope no longer identifies the approved directory";

bool workspace_relative(const char *s, bool dot) {
    if (!s || !*s || strnlen(s, PATH_MAX) == PATH_MAX) return false;
    if (dot && !strcmp(s, ".")) return true;
    unsigned depth = 0;
    for (;;) {
        const char *p = s;
        if (++depth > WORKSPACE_DEPTH || *p == '.') return false;
        while (*p && *p != '/') {
            unsigned char c = *p;
            if (c < 32 || c == 127 || *p == '\\' ||
                (c == 0xc2 && (unsigned char)p[1] >= 0x80 && (unsigned char)p[1] <= 0x9f))
                return false;
            ++p;
        }
        if (p == s || p - s > NAME_MAX) return false;
        if (!*p) return true;
        s = p + 1;
    }
}

int workspace_pin(const char *relative, char **absolute, const char **err) {
    *absolute = NULL;
    if (!workspace_relative(relative, false)) { *err = bad_path; return -1; }
    return tool_child_pin(relative, absolute, err);
}

/* The interactive team scheduler holds one consent-time descriptor at a time.
 * This ownership is separate from single-agent slots and inherited worker FD 4. */
static int team_fd = -1;
static char *team_root;

const char *workspace_read_root(int fd) {
    return fd >= 0 && team_fd == fd ? team_root : NULL;
}

static const char *worker_root(int fd) {
    if (fd != 4) return NULL;
    switch (tool_child_mode()) {
    case 4: return getenv("TERM_LLM_CHILD_ROOT");
    case 0: return sw_proc_workspace_root();
    default: return NULL;
    }
}

static const char *definition_text(const char *name) {
    if (!strcmp(name, "read_file")) return
        "{\"type\":\"function\",\"function\":{\"name\":\"read_file\","
        "\"description\":\"Read numbered lines from a regular text file inside the approved workspace. Use a workspace-relative path.\","
        "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"path\"],\"properties\":{"
        "\"path\":{\"type\":\"string\"},\"start_line\":{\"type\":\"integer\"},\"end_line\":{\"type\":\"integer\"}}}}}";
    if (!strcmp(name, "glob")) return
        "{\"type\":\"function\",\"function\":{\"name\":\"glob\","
        "\"description\":\"List workspace-relative paths matching *, ?, bracket classes or whole-segment ** (recursive). Optional workspace-relative base path defaults to .\","
        "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"pattern\"],\"properties\":{"
        "\"pattern\":{\"type\":\"string\",\"maxLength\":512},\"path\":{\"type\":\"string\"}}}}}";
    if (!strcmp(name, "grep")) return
        "{\"type\":\"function\",\"function\":{\"name\":\"grep\","
        "\"description\":\"Search regular text files in the approved workspace with a JavaScript regex (one line at a time). Paths are workspace-relative; optional path defaults to . Files over 256 KiB are skipped and reported. Include/exclude accept a basename glob or a slash-delimited path glob.\","
        "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"pattern\"],\"properties\":{"
        "\"pattern\":{\"type\":\"string\",\"maxLength\":1024},\"path\":{\"type\":\"string\"},"
        "\"include\":{\"type\":\"string\",\"maxLength\":512},\"exclude\":{\"type\":\"string\",\"maxLength\":512},"
        "\"context_lines\":{\"type\":\"integer\",\"minimum\":0,\"maximum\":20},"
        "\"max_results\":{\"type\":\"integer\",\"minimum\":1,\"maximum\":1000},"
        "\"files_with_matches\":{\"type\":\"boolean\"}}}}}";
    return NULL;
}

json_t *workspace_tool_definition(const char *name) {
    const char *text = name ? definition_text(name) : NULL;
    return text ? json_loads(text, JSON_REJECT_DUPLICATES, NULL) : NULL;
}

typedef struct {
    char text[WORKSPACE_PATTERN + 1];
    const char *parts[WORKSPACE_DEPTH];
    unsigned n;
} WorkspacePattern;

static bool pattern_init(WorkspacePattern *pattern, const char *value) {
    if (!value || strlen(value) > WORKSPACE_PATTERN || !workspace_relative(value, true)) return false;
    strcpy(pattern->text, value);
    char *save = NULL;
    for (char *part = strtok_r(pattern->text, "/", &save); part; part = strtok_r(NULL, "/", &save))
        pattern->parts[pattern->n++] = part;
    return true;
}

static bool matches(const WorkspacePattern *pattern, const char *path, bool *can_descend) {
    bool states[WORKSPACE_DEPTH + 1] = {true};
    for (const char *p = path;;) {
        char component[NAME_MAX + 1];
        size_t n = strcspn(p, "/");
        if (!n || n > NAME_MAX) return false;
        memcpy(component, p, n);
        component[n] = '\0';
        bool next[WORKSPACE_DEPTH + 1] = {false};
        for (unsigned i = 0; i < pattern->n; i++) {
            if (!states[i]) continue;
            if (!strcmp(pattern->parts[i], "**")) {
                states[i + 1] = true; // zero components
                next[i] = true;       // consume this component
            } else if (!fnmatch(pattern->parts[i], component, FNM_PERIOD)) {
                next[i + 1] = true;
            }
        }
        memcpy(states, next, sizeof(states));
        if (!p[n]) break;
        p += n + 1;
    }
    for (unsigned i = 0; i < pattern->n; i++)
        if (states[i] && !strcmp(pattern->parts[i], "**")) states[i + 1] = true;
    if (can_descend) {
        *can_descend = false;
        for (unsigned i = 0; i < pattern->n; i++)
            if (states[i]) { *can_descend = true; break; }
    }
    return states[pattern->n];
}

static bool validate(const char *name, json_t *args, bool scope_paths, const char **err) {
    json_t *def = workspace_tool_definition(name);
    if (!def) { *err = "unknown workspace read tool"; return false; }
    int invalid = tool_validate(json_object_get(json_object_get(def, "function"), "parameters"), args, err);
    json_decref(def);
    if (invalid) return false;
    if (!scope_paths) return true;
    bool file = !strcmp(name, "read_file");
    const char *path = tool_str(args, "path");
    if ((file || path) && !workspace_relative(path, !file)) { *err = bad_path; return false; }
    if (file) return true;
    const char *p = tool_str(args, "pattern");
    if (!strcmp(name, "glob")) {
        WorkspacePattern pattern = {0};
        if (pattern_init(&pattern, p)) return true;
    } else {
        WorkspacePattern include = {0}, exclude = {0};
        const char *i = tool_str(args, "include"), *e = tool_str(args, "exclude");
        if (p && strlen(p) <= WORKSPACE_GREP_PATTERN &&
            (!i || !*i || pattern_init(&include, i)) && (!e || !*e || pattern_init(&exclude, e)))
            return true;
    }
    *err = "invalid workspace search pattern";
    return false;
}

bool workspace_tool_validate(const char *name, json_t *args, const char **err) {
    return validate(name, args, true, err);
}

typedef struct {
    int rootfd;
    const char *root, *err;
    char path[PATH_MAX];
    size_t base_len;
    unsigned visits, results, max;
    size_t used, searched;
    bool truncated, finished, grep, names, oversized, unreadable;
    int context;
    WorkspacePattern match, include, exclude;
    JSRuntime *rt;
    JSContext *js;
    JSValue regex;
    char text[WORKSPACE_DISPLAY + 192]; // reserve space for all three limit notices
} WorkspaceSearch;

/* Always resolve the entire relative path beneath the original descriptor.
 * Never open descendants through an iterator which may have been relocated. */
static int open_inode(WorkspaceSearch *s, const char *path) {
    if (!*path) path = ".";
    struct open_how how = {
        .flags = O_PATH | O_CLOEXEC,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV,
    };
    int fd = (int)syscall(SYS_openat2, s->rootfd, path, &how, sizeof how);
    if (fd < 0) return -1;
    struct stat st;
    char full[PATH_MAX];
    int n = snprintf(full, sizeof full, "%s/%s", s->root, strcmp(path, ".") ? path : "");
    if (fstat(fd, &st) < 0 || (!S_ISDIR(st.st_mode) && !S_ISREG(st.st_mode)) ||
        n < 0 || (size_t)n >= sizeof full || tool_config_read_protected(full, fd)) {
        close(fd);
        return -1;
    }
    return fd;
}

static bool stop(WorkspaceSearch *s) {
    if (cm_local_stop()) s->err = "workspace read interrupted or timed out";
    return s->finished || s->err;
}

static void output(WorkspaceSearch *s, const char *path, size_t line, const char *text, size_t n, bool match) {
    char prefix[PATH_MAX + 32];
    char sep = match ? ':' : '-';
    int len = line ? snprintf(prefix, sizeof prefix, "%s%c%zu%c", path, sep, line, sep)
                   : snprintf(prefix, sizeof prefix, "%s", path);
    bool clipped = n > WORKSPACE_ROW_TEXT;
    if (clipped) n = WORKSPACE_ROW_TEXT;
    if (len < 0 || (size_t)len >= sizeof prefix || (size_t)len + n + (clipped ? 4 : 1) > WORKSPACE_DISPLAY - s->used) {
        s->truncated = s->finished = true;
        return;
    }
    memcpy(s->text + s->used, prefix, (size_t)len);
    s->used += (size_t)len;
    if (n) { memcpy(s->text + s->used, text, n); s->used += n; }
    if (clipped) { memcpy(s->text + s->used, "...", 3); s->used += 3; }
    s->text[s->used++] = '\n';
}

static int regex_stop(JSRuntime *rt, void *opaque) {
    (void)rt;
    (void)opaque;
    return cm_local_stop();
}

static bool regex_init(WorkspaceSearch *s, const char *pattern) {
    /* Only immutable code is evaluated; the provider pattern is passed as data.
     * Vendored QuickJS enforces heap/stack bounds and polls our stop hook in
     * regex execution, including on pathological backtracking patterns. */
    static const char factory[] = "(p => { const re = new RegExp(p); return line => re.test(line); })";
    s->rt = JS_NewRuntime();
    if (!s->rt) return false;
    JS_SetMemoryLimit(s->rt, 8 * 1024 * 1024);
    JS_SetMaxStackSize(s->rt, 128 * 1024);
    JS_SetCanBlock(s->rt, false);
    JS_SetInterruptHandler(s->rt, regex_stop, NULL);
    s->js = JS_NewContext(s->rt);
    if (!s->js) return false;
    JSValue make = JS_Eval(s->js, factory, sizeof factory - 1, "<workspace grep>", JS_EVAL_TYPE_GLOBAL);
    JSValue value = JS_NewString(s->js, pattern);
    if (!JS_IsException(make) && !JS_IsException(value))
        s->regex = JS_Call(s->js, make, JS_UNDEFINED, 1, &value);
    JS_FreeValue(s->js, value);
    JS_FreeValue(s->js, make);
    return JS_IsFunction(s->js, s->regex);
}

static bool filter(const WorkspacePattern *p, const char *path) {
    if (p->n == 1) {
        const char *base = strrchr(path, '/');
        return matches(p, base ? base + 1 : path, NULL);
    }
    return matches(p, path, NULL);
}

static void grep_file(WorkspaceSearch *s, const struct stat *info) {
    if ((s->include.n && !filter(&s->include, s->path)) ||
        (s->exclude.n && filter(&s->exclude, s->path))) return;
    if (info->st_size > WORKSPACE_FILE_MAX) { s->oversized = true; return; }
    const char *ignored = NULL;
    int fd = tool_child_open_read(s->rootfd, s->root, s->path, &ignored);
    if (fd < 0) { s->unreadable = true; return; }
    size_t len;
    size_t remaining = WORKSPACE_SEARCH_BYTES - s->searched;
    if (remaining < WORKSPACE_FILE_MAX) {
        close(fd);
        s->truncated = s->finished = true;
        return;
    }
    char *data = workspace_read_fd(fd, WORKSPACE_FILE_MAX, &len, &ignored);
    close(fd);
    if (!data) { s->unreadable = true; return; }
    s->searched += len;
    if (memchr(data, '\0', len)) { free(data); return; }
    size_t starts[21] = {0}, ends[21] = {0}, last = 0, trailing = 0;
    for (size_t line = 1, pos = 0; pos < len && !stop(s); ++line) {
        const char *nl = memchr(data + pos, '\n', len - pos);
        size_t width = nl ? (size_t)(nl - (data + pos)) : len - pos;
        size_t text_len = width && data[pos + width - 1] == '\r' ? width - 1 : width;
        starts[line % 21] = pos;
        ends[line % 21] = text_len;
        JSValue input = JS_NewStringLen(s->js, data + pos, text_len);
        JSValue result = JS_IsException(input) ? JS_EXCEPTION : JS_Call(s->js, s->regex, JS_UNDEFINED, 1, &input);
        JS_FreeValue(s->js, input);
        if (JS_IsException(result)) { s->err = "workspace regex execution failed or timed out"; break; }
        bool hit = JS_ToBool(s->js, result) > 0;
        JS_FreeValue(s->js, result);
        if (hit && s->results == s->max) { s->truncated = s->finished = true; break; }
        if (hit && s->names) { output(s, s->path, 0, NULL, 0, true); ++s->results; break; }
        if (hit) {
            size_t prior = line > (size_t)s->context ? line - s->context : 1;
            if (prior <= last) prior = last + 1;
            for (; prior < line && !stop(s); ++prior)
                output(s, s->path, prior, data + starts[prior % 21], ends[prior % 21], false);
            ++s->results;
            trailing = line + s->context;
        }
        if ((hit || line <= trailing) && !stop(s)) {
            output(s, s->path, line, data + pos, text_len, hit);
            last = line;
        }
        pos += width + 1;
    }
    free(data);
}

static bool spend(WorkspaceSearch *s) {
    if (stop(s)) return false;
    if (++s->visits <= WORKSPACE_VISITS) return true;
    s->truncated = s->finished = true;
    return false;
}

static void search(WorkspaceSearch *s, size_t len, unsigned depth) {
    if (!spend(s)) return;
    struct stat st;
    int inode = open_inode(s, s->path);
    if (inode < 0 || fstat(inode, &st) < 0) {
        if (inode >= 0) close(inode);
        if (!depth) s->err = "workspace search path is missing, unsafe, or inaccessible";
        return;
    }
    bool directory = S_ISDIR(st.st_mode);
    if (s->grep && !directory) grep_file(s, &st);
    if (!s->grep) {
        if (!depth && !directory) s->err = "glob base path must be a directory";
        const char *relative = depth ? s->path + s->base_len + (s->base_len != 0) : ".";
        bool can_descend = true;
        if (matches(&s->match, relative, depth ? &can_descend : NULL) && !stop(s)) {
            if (!directory && st.st_nlink != 1) { close(inode); return; }
            if (s->results == s->max) s->truncated = s->finished = true;
            else { output(s, *s->path ? s->path : ".", 0, NULL, 0, true); ++s->results; }
        }
        if (!can_descend || (!depth && !strcmp(s->match.parts[0], "."))) directory = false;
    }
    if (!directory || stop(s)) { close(inode); return; }
    if (depth >= WORKSPACE_DEPTH) { s->truncated = true; close(inode); return; }
    int scan = openat(inode, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    close(inode);
    DIR *dir = scan >= 0 ? fdopendir(scan) : NULL;
    if (!dir) {
        if (scan >= 0) close(scan);
        if (!depth) s->err = "cannot enumerate workspace search directory";
        return;
    }
    for (struct dirent *entry; !stop(s) && (entry = readdir(dir));) {
        if (!spend(s)) break; // count rejected entries too
        const char *name = entry->d_name;
        if (!workspace_relative(name, false)) continue;
        size_t n = strlen(name), slash = len > 0;
        if (len + slash + n >= sizeof s->path) { s->truncated = true; continue; }
        if (slash) s->path[len] = '/';
        memcpy(s->path + len + slash, name, n + 1);
        search(s, len + slash + n, depth + 1);
        s->path[len] = '\0';
    }
    closedir(dir);
}

static char *walk_search(int rootfd, const char *root, const char *name, json_t *args, const char **err) {
    WorkspaceSearch *s = calloc(1, sizeof *s);
    if (!s) { *err = "out of memory"; return NULL; }
    const char *p = tool_str(args, "pattern"), *base = tool_str(args, "path");
    s->root = root;
    s->rootfd = rootfd;
    s->regex = JS_UNDEFINED;
    s->grep = !strcmp(name, "grep");
    if (base && strcmp(base, ".")) {
        strcpy(s->path, base);
        s->base_len = strlen(base);
    }
    if (s->grep) {
        s->context = tool_int(args, "context_lines", 2);
        s->max = (unsigned)tool_int(args, "max_results", 100);
        s->names = json_is_true(json_object_get(args, "files_with_matches"));
        if (s->names) s->context = 0;
        pattern_init(&s->include, tool_str(args, "include"));
        pattern_init(&s->exclude, tool_str(args, "exclude"));
        if (!regex_init(s, p)) s->err = "invalid workspace regex or insufficient resources";
    } else {
        s->max = WORKSPACE_GLOB_MAX;
        pattern_init(&s->match, p);
    }
    search(s, s->base_len, 0);
    if (s->js) { JS_FreeValue(s->js, s->regex); JS_FreeContext(s->js); }
    if (s->rt) JS_FreeRuntime(s->rt);
    (void)stop(s);
    char *result = NULL;
    if (s->err) *err = s->err;
    else {
        if (s->truncated) {
            const char msg[] = "[Workspace search results truncated.]\n";
            memcpy(s->text + s->used, msg, sizeof msg - 1);
            s->used += sizeof msg - 1;
        }
        if (s->oversized) {
            const char msg[] = "[Search incomplete: files over 256 KiB were not searched.]\n";
            memcpy(s->text + s->used, msg, sizeof msg - 1);
            s->used += sizeof msg - 1;
        }
        if (s->unreadable) {
            const char msg[] = "[Search incomplete: some files could not be read.]\n";
            memcpy(s->text + s->used, msg, sizeof msg - 1);
            s->used += sizeof msg - 1;
        }
        if (!s->used) {
            const char *msg = s->grep ? "No matches found." : "No files found.";
            s->used = strlen(msg);
            memcpy(s->text, msg, s->used);
        }
        result = workspace_read_text(s->text, s->used, err);
    }
    free(s);
    return result;
}

char *workspace_tool_at(int fd, const char *root, const char *name, json_t *args, const char **err) {
    if (!root || !tool_child_root_valid(fd, root)) { *err = bad_root; return NULL; }
    if (!validate(name, args, true, err)) return NULL;
    bool own_deadline = !cm_local_deadline_ms();
    if (own_deadline) {
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now)) { *err = "workspace timer unavailable"; return NULL; }
        cm_local_begin((uint64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000 + 3000);
    }
    char *text = NULL;
    if (!strcmp(name, "read_file")) {
        int input = tool_child_open_read(fd, root, tool_str(args, "path"), err);
        if (input >= 0) { text = workspace_read_lines(input, args, err); close(input); }
    } else text = walk_search(fd, root, name, args, err);
    if (text && (!tool_child_root_valid(fd, root) || cm_local_stop())) {
        free(text);
        text = NULL;
        *err = "workspace read stopped or scope changed";
    }
    if (own_deadline) cm_local_end();
    return text;
}

char *workspace_tool(int fd, const char *name, json_t *args, const char **err) {
    return workspace_tool_at(fd, worker_root(fd), name, args, err);
}

static bool wire_string(const uint8_t *s, size_t n, size_t max) {
    return n <= max && (!n || (s && !memchr(s, '\0', n)));
}

uint64_t term_workspace_read(const uint8_t *raw_op, size_t op_len, int64_t fd,
                      const uint8_t *raw_name, size_t name_len,
                      const uint8_t *raw_args, size_t args_len, uint8_t *out, size_t cap) {
    if (!out || !cap || !wire_string(raw_op, op_len, 8) ||
        !wire_string(raw_name, name_len, 16) || !wire_string(raw_args, args_len, WORKSPACE_ARGS_MAX)) return 0;
    char op[9] = {0}, name[17] = {0}, number[32];
    if (op_len) memcpy(op, raw_op, op_len);
    if (name_len) memcpy(name, raw_name, name_len);
    const char *text = NULL, *err = "invalid workspace request";
    char *owned = NULL;
    if (!strcmp(op, "open") && tool_child_mode() == 0 && team_fd < 0 && cap >= sizeof number) {
        char *cwd = args_len ? strndup((const char *)raw_args, args_len) : NULL;
        team_fd = workspace_pin(cwd, &team_root, &err);
        free(cwd);
        if (team_fd >= 0) { snprintf(number, sizeof number, "%d", team_fd); text = number; }
    } else if (!strcmp(op, "root") && fd >= 0 && fd == team_fd && team_root &&
               tool_child_root_valid(team_fd, team_root)) {
        // Trusted, terminal-only build disclosure. Never use this path as a grant.
        text = team_root;
    } else if (!strcmp(op, "close") && fd >= 0 && fd == team_fd) {
        close(team_fd);
        team_fd = -1;
        free(team_root);
        team_root = NULL;
        text = "";
    } else if (!strcmp(op, "define")) {
        text = definition_text(name);
    } else if ((!strcmp(op, "read") || !strcmp(op, "validate")) && args_len) {
        json_t *args = json_loadb((const char *)raw_args, args_len, JSON_REJECT_DUPLICATES, NULL);
        if (args) {
            if (!strcmp(op, "validate")) {
                if (validate(name, args, false, &err)) text = "";
            } else if (fd >= 0 && fd <= INT_MAX) {
                text = owned = workspace_tool((int)fd, name, args, &err);
            }
        }
        json_decref(args);
    }
    out[0] = text ? '+' : '-';
    if (!text) text = err ? err : "invalid workspace request";
    size_t n = strlen(text);
    if (n < cap) memcpy(out + 1, text, n);
    free(owned);
    return n < cap ? n + 1 : 0;
}
