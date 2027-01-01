#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define PROFILE_LIMIT (64 * 1024)
#define SCRIPT_OUTPUT_LIMIT (32 * 1024)
#define SCRIPT_ARGS_LIMIT 8192
#define SCRIPT_ARG_COUNT 128

static bool name_ok(const char *name, size_t limit) {
    if (!name || !*name || strlen(name) > limit || strstr(name, "..")) return false;
    for (size_t i = 0; name[i]; i++) {
        unsigned char c = name[i];
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || (i && (c == '.' || c == '-' || c == '_'))) continue;
        return false;
    }
    return true;
}

// Open every component without following symlinks. This authority is the user
// installation only, separate from cwd and the model's workspace grants.
static int installed_file(const char *name, const char *subdir, const char *leaf) {
    const char *root = getenv("HOME");
    char path[PATH_MAX];
    if (!root || root[0] != '/' || !root[1]) { errno = ENOENT; return -1; }
    int n = snprintf(path, sizeof(path), "%s/.config/term-llm/agents/%s/%s%s",
                     root, name, subdir, leaf);
    if (n < 0 || (size_t)n >= sizeof(path)) { errno = ENAMETOOLONG; return -1; }
    int fd = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return -1;
    char *save = NULL;
    char *part = strtok_r(path, "/", &save);
    while (part) {
        char *next = strtok_r(NULL, "/", &save);
        int child = -1;
        if (!strcmp(part, ".") || !strcmp(part, "..")) errno = EINVAL;
        else child = openat(fd, part, O_PATH | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW |
                                      (next ? O_DIRECTORY : 0));
        int saved_errno = errno;
        close(fd);
        if (child < 0) { errno = saved_errno; return -1; }
        fd = child;
        part = next;
    }
    return fd;
}

static bool trusted_regular(int fd, struct stat *st) {
    return fstat(fd, st) == 0 && S_ISREG(st->st_mode) &&
           (st->st_uid == geteuid() || st->st_uid == 0) &&
           !(st->st_mode & (S_IWGRP | S_IWOTH | S_ISUID | S_ISGID));
}

static int reopen_file(int pinned) {
#ifdef __APPLE__
    return term_mac_reopen(pinned, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
#else
    char path[PATH_MAX];
    tool_exec_fd_path(pinned, path);
    return open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
#endif
}

static bool text_control(const unsigned char *p) {
    return (*p < 0x20 && *p != '\t' && *p != '\n') || *p == 0x7f ||
           (*p == 0xc2 && p[1] >= 0x80 && p[1] <= 0x9f);
}

char *tool_profile(const char *name, const char **err) {
    if (!name_ok(name, 64)) { *err = "invalid agent name"; return NULL; }
    int pinned = installed_file(name, "", "system.md");
    if (pinned < 0) {
        const char *fallback = NULL;
        if (errno == ENOENT && !strcmp(name, "default"))
            fallback = "You are a helpful assistant.";
        else if (errno == ENOENT && !strcmp(name, "developer"))
            fallback = "You are a software developer. Explain practical changes and how to verify them.";
        if (fallback) {
            char *text = strdup(fallback);
            if (!text) *err = "out of memory";
            return text;
        }
        *err = "installed agent profile unavailable";
        return NULL;
    }
    struct stat st;
    int fd = trusted_regular(pinned, &st) && st.st_size <= PROFILE_LIMIT
        ? reopen_file(pinned) : -1;
    close(pinned);
    if (fd < 0) { *err = "installed agent profile unreadable or too large"; return NULL; }
    char *text = malloc(PROFILE_LIMIT + 2);
    if (!text) { close(fd); *err = "out of memory"; return NULL; }
    size_t n = 0;
    while (n <= PROFILE_LIMIT) {
        ssize_t got = read(fd, text + n, PROFILE_LIMIT + 1 - n);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) { n = PROFILE_LIMIT + 1; break; }
        if (!got) break;
        n += (size_t)got;
    }
    close(fd);
    if (n > PROFILE_LIMIT) { *err = "installed agent profile unreadable or too large"; goto fail; }
    text[n] = '\0';
    size_t i = 0, j = 0;
    for (; i < n; i++) {
        if (text[i] == '\r' && text[i + 1] == '\n') continue;
        if (text_control((const unsigned char *)text + i)) break;
        text[j++] = text[i];
    }
    text[j] = '\0';
    json_t *valid = i == n && j ? json_stringn(text, j) : NULL;
    if (valid) { json_decref(valid); return text; }
    *err = "installed agent profile must be plain UTF-8 text";
fail:
    free(text);
    return NULL;
}

TOOL_HANDLER(initiate_handover) {
    const char *name = tool_str(args, "agent");
    if (!name || strlen(name) != json_string_length(json_object_get(args, "agent"))) {
        *err = "invalid agent name";
        return NULL;
    }
    char *system = tool_profile(name, err);
    if (!system) return NULL;
    char *persona = strdup(name);
    char *result = strdup("{\"status\":\"confirmed\"}");
    if (!persona || !result) {
        free(system);
        free(persona);
        free(result);
        *err = "out of memory";
        return NULL;
    }
    free(tool_persona);
    free(tool_system);
    tool_persona = persona;
    tool_system = system;
    return result;
}

// Decode quotes and escapes into argv, never performing shell expansion.
static bool script_words(const char *src, char *out, char *argv[]) {
    size_t count = 1;
    while (*src) {
        if (*src == ' ' || *src == '\t') { src++; continue; }
        if (count > SCRIPT_ARG_COUNT) return false;
        argv[count++] = out;
        char quote = 0;
        while (*src) {
            char c = *src;
            if (!quote && (c == ' ' || c == '\t')) break;
            if (c == '\n' || text_control((const unsigned char *)src)) return false;
            src++;
            if (c == '\\' && quote != '\'') {
                if (!*src || *src == '\n' || text_control((const unsigned char *)src)) return false;
                *out++ = *src++;
            } else if (quote && c == quote) quote = 0;
            else if (!quote && (c == '\'' || c == '"')) quote = c;
            else *out++ = c;
        }
        if (quote) return false;
        *out++ = '\0';
    }
    argv[count] = NULL;
    return true;
}

static const char *script_text(char *text) {
    if (!text) return "";
    unsigned char *src = (unsigned char *)text, *dst = src;
    while (*src) {
        if (!text_control(src)) *dst++ = *src++;
        else src += *src == 0xc2 ? 2 : 1;
    }
    *dst = 0;
    json_t *valid = json_string(text);
    if (!valid) return "[non-UTF-8 output omitted]";
    json_decref(valid);
    return text;
}

TOOL_HANDLER(run_agent_script) {
    const char *name = tool_persona ? tool_persona : "default";
    const char *script = tool_str(args, "script");
    if (!name_ok(name, 64) || !name_ok(script, 128) ||
        strlen(script) != json_string_length(json_object_get(args, "script"))) {
        *err = "invalid installed script name";
        return NULL;
    }
    json_t *raw = json_object_get(args, "args");
    const char *words = raw ? json_string_value(raw) : "";
    char storage[SCRIPT_ARGS_LIMIT + 1];
    char *argv[SCRIPT_ARG_COUNT + 2];
    if (!words || (raw && strlen(words) != json_string_length(raw)) ||
        strlen(words) > SCRIPT_ARGS_LIMIT || !script_words(words, storage, argv)) {
        *err = "invalid script arguments";
        return NULL;
    }
    json_t *time = json_object_get(args, "timeout_seconds");
    json_int_t seconds = time ? json_integer_value(time) : 30;
    if ((time && !json_is_integer(time)) || seconds < 1 || seconds > 300) {
        *err = "script timeout must be between 1 and 300 seconds";
        return NULL;
    }
    int fd = installed_file(name, "scripts/", script);
    struct stat st;
    if (fd < 0 || !trusted_regular(fd, &st) || !(st.st_mode & 0111)) {
        if (fd >= 0) close(fd);
        *err = "installed executable script unavailable";
        return NULL;
    }
    // Execute the checked inode, not a path that could have been replaced.
    char path[PATH_MAX];
    tool_exec_fd_path(fd, path);
    argv[0] = path;
    char *out = NULL, *errors = NULL, *result = NULL;
    int status = 0;
    int rc = tool_exec_profile(fd, argv, (int)seconds, SCRIPT_OUTPUT_LIMIT,
                     &out, &errors, &status, err);
    close(fd);
    if (rc == 0) {
        if (status != 0) *err = status == 124 ? "installed script timed out" : "installed script exited unsuccessfully";
        else if (asprintf(&result, "stdout:\n%s\nstderr:\n%s\nexit_code: %d",
                          script_text(out), script_text(errors), status) < 0) {
            result = NULL;
            *err = "out of memory";
        }
    }
    free(out);
    free(errors);
    return result;
}
