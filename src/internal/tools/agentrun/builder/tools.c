#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/builder/tools.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/agentrun/builder/runner_tests.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/openat2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

enum { BUILD_TEXT_MAX = 16 * 1024 };

static bool is_reader(const char *name) {
    return !strcmp(name, "read_file") || !strcmp(name, "glob") || !strcmp(name, "grep");
}

static const char edit_def[] =
    "{\"type\":\"function\",\"function\":{\"name\":\"edit_file\","
    "\"description\":\"Replace a unique literal old_text in an existing UTF-8 text file in this private working copy (16 KiB max). No elision.\","
    "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"path\",\"old_text\",\"new_text\"],\"properties\":{"
    "\"path\":{\"type\":\"string\"},\"old_text\":{\"type\":\"string\",\"minLength\":1},\"new_text\":{\"type\":\"string\"}}}}}";
static const char write_def[] =
    "{\"type\":\"function\",\"function\":{\"name\":\"write_file\","
    "\"description\":\"Create or overwrite a UTF-8 text file in an existing directory of this private working copy (16 KiB max).\","
    "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"path\",\"content\"],\"properties\":{"
    "\"path\":{\"type\":\"string\"},\"content\":{\"type\":\"string\"}}}}}";
static const char shell_def[] =
    "{\"type\":\"function\",\"function\":{\"name\":\"shell\","
    "\"description\":\"Run only the single explicitly approved test command in the isolated private copy. Run once after editing: further writes will be refused. No shell interpreter or other arguments.\","
    "\"parameters\":{\"type\":\"object\",\"additionalProperties\":false,\"required\":[\"command\"],\"properties\":{"
    "\"command\":{\"type\":\"string\"}}}}}";

json_t *build_tool_definition(const char *name, const char *approved_test) {
    if (!name) return NULL;
    if (is_reader(name)) return workspace_tool_definition(name);
    const char *def = !strcmp(name, "edit_file") ? edit_def :
                      !strcmp(name, "write_file") ? write_def :
                      !strcmp(name, "shell") && approved_test && build_test_command_valid(approved_test) ? shell_def : NULL;
    if (!def) return NULL;
    json_t *result = json_loads(def, JSON_REJECT_DUPLICATES, NULL);
    if (result && def == shell_def) {
        json_t *schema = json_object_get(json_object_get(result, "function"), "parameters");
        json_t *command = json_object_get(json_object_get(schema, "properties"), "command");
        if (json_object_set_new(command, "enum", json_pack("[s]", approved_test))) {
            json_decref(result);
            return NULL;
        }
    }
    return result;
}

static bool granted(const char *csv, const char *name) {
    if (!csv || !*csv || !name || !*name) return false;
    size_t want = strlen(name);
    for (const char *p = csv; *p;) {
        size_t n = strcspn(p, ",");
        if (n == want && !memcmp(p, name, n)) return true;
        p += n;
        if (*p) ++p;
    }
    return false;
}

static bool patchable_path(const char *path) {
    if (!workspace_relative(path, false)) return false;
    for (const unsigned char *p = (const unsigned char *)path; *p; ++p) {
        unsigned char c = *p;
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
              c == '_' || c == '-' || c == '+' || c == '.' || c == '/')) return false;
    }
    return true;
}

static bool plain_text(const char *s, size_t n) {
    if (!s || n > BUILD_TEXT_MAX) return false;
    const unsigned char *p = (const unsigned char *)s;
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = p[i];
        if ((c < 32 && c != '\n' && c != '\t' && !(c == '\r' && i + 1 < n && p[i+1] == '\n')) ||
            c == 127 || (c == 0xc2 && i + 1 < n && p[i+1] >= 0x80 && p[i+1] <= 0x9f) ||
            (c == 0xe2 && i + 2 < n && ((p[i+1] == 0x80 && p[i+2] >= 0xaa && p[i+2] <= 0xae) ||
                                       (p[i+1] == 0x81 && p[i+2] >= 0xa6 && p[i+2] <= 0xa9)))) return false;
    }
    json_t *check_utf8 = json_stringn(s, n);
    bool ok = check_utf8 != NULL;
    json_decref(check_utf8);
    return ok;
}

bool build_tool_validate(const char *ceiling_csv, const char *approved_test,
                      const char *name, json_t *args, const char **err) {
    *err = NULL;
    if (!granted(ceiling_csv, name)) { *err = "tool is outside the approved builder grant"; return false; }
    if (is_reader(name)) return workspace_tool_validate(name, args, err);
    bool shell = !strcmp(name, "shell"), edit = !strcmp(name, "edit_file");
    if (shell) {
        const char *requested = tool_str(args, "command");
        if (!approved_test || !build_test_command_valid(approved_test) || !requested || strcmp(approved_test, requested)) {
            *err = "test command does not match the exact terminal approval";
            return false;
        }
    }
    json_t *def = build_tool_definition(name, approved_test);
    if (!def) { *err = "unsupported builder tool"; return false; }
    json_t *schema = json_object_get(json_object_get(def, "function"), "parameters");
    int invalid = tool_validate(schema, args, err);
    json_decref(def);
    if (invalid) return false;
    if (shell) return true;
    const char *path = tool_str(args, "path");
    if (!patchable_path(path)) {
        *err = "builder write path must be visible and relative, using only ASCII letters, numbers, _, -, +, . and /";
        return false;
    }
    json_t *content = json_object_get(args, edit ? "new_text" : "content");
    json_t *old = edit ? json_object_get(args, "old_text") : NULL;
    if (!plain_text(json_string_value(content), json_string_length(content)) ||
        (edit && !plain_text(json_string_value(old), json_string_length(old)))) {
        *err = "builder writes require plain UTF-8 text up to 16 KiB";
        return false;
    }
    return true;
}

static json_t *result(const char *status, const char *text) {
    return json_pack("{s:s,s:s}", "status", status, "text", text ? text : "builder tool failed");
}

static int open_at(int dir, const char *name, unsigned flags) {
    struct open_how how = {
        .flags = O_PATH | O_CLOEXEC | flags,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV,
    };
    return (int)syscall(SYS_openat2, dir, name, &how, sizeof how);
}

static int destination(int dir, const char *name, struct stat *st) {
    int fd = open_at(dir, name, 0);
    if (fd < 0) return errno == ENOENT ? 0 : -1;
    bool ok = fstat(fd, st) == 0 && S_ISREG(st->st_mode) && st->st_nlink == 1;
    close(fd);
    return ok ? 1 : -1;
}

static bool unchanged(const struct stat *a, const struct stat *b) {
    return a->st_ino == b->st_ino && a->st_dev == b->st_dev && a->st_mode == b->st_mode &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static int temp_file(int dir, char name[37]) {
    unsigned char random[16];
    static const char hex[] = "0123456789abcdef";
    if (getentropy(random, sizeof random) < 0) return -1;
    memcpy(name, ".bt-", 4);
    for (size_t i = 0; i < sizeof random; ++i) {
        name[4 + i * 2] = hex[random[i] >> 4];
        name[5 + i * 2] = hex[random[i] & 15];
    }
    name[36] = '\0';
    return openat(dir, name, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600);
}

static bool save_file(int rootfd, const char *root, int dir, const char *parent,
                      const char *name, const char *data, size_t len, const struct stat *original) {
    char temp[37];
    int fd = temp_file(dir, temp);
    if (fd < 0) return false;
    while (len && !cm_local_stop()) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        len -= (size_t)n;
        data += n;
    }
    struct stat prepared, current;
    bool ready = !len && fchmod(fd, original ? original->st_mode & 0777 : 0644) == 0 && fstat(fd, &prepared) == 0;
    if (close(fd) < 0) ready = false;
    int check_dir = ready && !cm_local_stop() && tool_child_root_valid(rootfd, root)
        ? open_at(rootfd, parent, O_DIRECTORY) : -1;
    bool saved = false;
    if (check_dir >= 0 && tool_child_same_directory(dir, check_dir) &&
        destination(check_dir, temp, &current) == 1 && unchanged(&prepared, &current)) {
        int state = destination(check_dir, name, &current);
        if (original && state == 1 && unchanged(original, &current))
            saved = renameat(check_dir, temp, check_dir, name) == 0;
        else if (!original && state == 0)
            saved = renameat2(check_dir, temp, check_dir, name, RENAME_NOREPLACE) == 0;
    }
    if (check_dir >= 0) close(check_dir);
    if (!saved) unlinkat(dir, temp, 0);
    return saved;
}

static json_t *mutate(int rootfd, const char *root, const char *tool, json_t *args) {
    const char *path = tool_str(args, "path"), *err = NULL;
    bool edit = !strcmp(tool, "edit_file");
    char absolute[PATH_MAX], rel[PATH_MAX];
    int full = snprintf(absolute, sizeof absolute, "%s/%s", root, path);
    if (full < 0 || (size_t)full >= sizeof absolute) return result("refused", "builder path is too long");
    strcpy(rel, path); // workspace_relative has already bounded length.
    char *slash = strrchr(rel, '/');
    const char *name = slash ? slash + 1 : rel;
    if (slash) *slash = '\0';
    const char *parent = slash ? rel : ".";
    int dir = open_at(rootfd, parent, O_DIRECTORY);
    if (dir < 0) return result("refused", "builder file parent is missing or unsafe");
    json_t *answer = NULL;
    char *original = NULL, *replacement = NULL;
    struct stat st, loaded;
    int state = destination(dir, name, &st);
    if (state < 0 || tool_config_read_protected(absolute, dir)) {
        answer = result("refused", "builder target is protected or not a regular single-link file");
        goto done;
    }
    size_t original_len = 0;
    if (state == 1) {
        int file = tool_child_open_read(rootfd, root, path, &err);
        if (file < 0) { answer = result("refused", err); goto done; }
        if (fstat(file, &loaded) == 0 && unchanged(&st, &loaded))
            original = workspace_read_fd(file, BUILD_TEXT_MAX, &original_len, &err);
        close(file);
        if (!plain_text(original, original_len)) {
            answer = result("refused", "builder target must be plain UTF-8 text up to 16 KiB");
            goto done;
        }
    } else if (edit) {
        answer = result("error", "edit_file requires an existing file");
        goto done;
    }
    json_t *value = json_object_get(args, edit ? "new_text" : "content");
    const char *data = json_string_value(value);
    size_t len = json_string_length(value);
    if (edit) {
        const char *old = tool_str(args, "old_text");
        size_t n = strlen(old);
        const char *match = memmem(original, original_len, old, n);
        if (!match) { answer = result("error", "old_text was not found"); goto done; }
        size_t start = (size_t)(match - original);
        if (memmem(match + 1, original_len - start - 1, old, n)) {
            answer = result("error", "old_text is ambiguous; add unique context");
            goto done;
        }
        if (original_len - n + len > BUILD_TEXT_MAX) {
            answer = result("refused", "edited file would exceed 16 KiB");
            goto done;
        }
        replacement = malloc(original_len - n + len + 1);
        if (!replacement) { answer = result("error", "out of memory"); goto done; }
        memcpy(replacement, original, start);
        memcpy(replacement + start, data, len);
        memcpy(replacement + start + len, match + n, original_len - start - n);
        data = replacement;
        len += original_len - n;
        if (!plain_text(data, len)) {
            answer = result("refused", "edited file would contain unsupported text controls");
            goto done;
        }
    }
    if (original && original_len == len && !memcmp(original, data, len))
        answer = result("ok", "File unchanged.");
    else if (!save_file(rootfd, root, dir, parent, name, data, len, state == 1 ? &st : NULL))
        answer = result("error", "builder could not atomically save file");
    else answer = result("ok", edit ? "Edited file in private copy." : "Wrote file in private copy.");
done:
    free(original);
    free(replacement);
    close(dir);
    return answer;
}

json_t *build_tool_call(int rootfd, const char *root, const char *ceiling_csv,
                     const char *approved_test, const char *name, json_t *args) {
    const char *err = NULL;
    if (!build_tool_validate(ceiling_csv, approved_test, name, args, &err)) return result("refused", err);
    if (!root || !tool_child_root_valid(rootfd, root)) return result("refused", "private workspace identity changed");
    if (!strcmp(name, "shell")) return build_test_run(rootfd, approved_test, tool_str(args, "command"));
    if (is_reader(name)) {
        char *text = workspace_tool_at(rootfd, root, name, args, &err);
        json_t *answer = result(text ? "ok" : "error", text ? text : err);
        free(text);
        return answer;
    }
    return mutate(rootfd, root, name, args);
}
