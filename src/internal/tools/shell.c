#define _GNU_SOURCE
#include "internal/tools/local_tools.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static bool shell_string(json_t *value, size_t min, size_t max) {
    if (!json_is_string(value)) return false;
    size_t len = json_string_length(value);
    return len >= min && len <= max && !memchr(json_string_value(value), 0, len);
}

static bool shell_env(json_t *env) {
    if (!json_is_object(env) || json_object_size(env) > 128) return false;
    size_t left = 64 * 1024;
    for (void *it = json_object_iter(env); it; it = json_object_iter_next(env, it)) {
        const char *key = json_object_iter_key(it);
        size_t len = json_object_iter_key_len(it);
        json_t *value = json_object_iter_value(it);
        if (!len || len > 1024 || memchr(key, '=', len) || memchr(key, 0, len) ||
            len + 2 > left || !shell_string(value, 0, left - len - 2)) return false;
        left -= len + 2 + json_string_length(value);
    }
    return true;
}

// These fields are descriptive only. They grant no permissions and do not
// make the subprocess confined or attribute its filesystem effects.
static bool shell_metadata(const char *key, json_t *value) {
    if (!strcmp(key, "description")) return shell_string(value, 0, 4096);
    if (!json_is_array(value) || json_array_size(value) > 128) return false;
    size_t i;
    json_t *entry;
    json_array_foreach(value, i, entry) {
        if (!strcmp(key, "affected_paths")) {
            if (!shell_string(entry, 1, 4096)) return false;
        } else {
            if (!json_is_object(entry) || json_object_size(entry) != 2 ||
                !shell_string(json_object_get(entry, "path"), 1, 4096) ||
                !shell_string(json_object_get(entry, "kind"), 1, 11)) return false;
            const char *kind = lt_str(entry, "kind");
            if (strcmp(kind, "transform") && strcmp(kind, "generate") &&
                strcmp(kind, "materialize")) return false;
        }
    }
    return true;
}

LT_TOOL(shell) {
    if (!json_is_object(args) || !shell_string(json_object_get(args, "command"), 1, 64 * 1024)) {
        *err = "shell requires a nonempty command of at most 64 KiB";
        return NULL;
    }
    int seconds = 30;
    const char *dir = NULL;
    json_t *env = NULL;
    for (void *it = json_object_iter(args); it; it = json_object_iter_next(args, it)) {
        const char *key = json_object_iter_key(it);
        json_t *value = json_object_iter_value(it);
        if (strlen(key) != json_object_iter_key_len(it)) goto invalid;
        if (!strcmp(key, "command")) continue;
        if (!strcmp(key, "timeout_seconds")) {
            if (!json_is_integer(value) || json_integer_value(value) < 1 ||
                json_integer_value(value) > 3600) {
                *err = "shell timeout_seconds must be an integer from 1 to 3600";
                return NULL;
            }
            seconds = (int)json_integer_value(value);
        } else if (!strcmp(key, "working_dir")) {
            if (!shell_string(value, 0, 4096)) {
                *err = "invalid shell working_dir";
                return NULL;
            }
            dir = json_string_value(value);
        } else if (!strcmp(key, "env")) {
            if (!shell_env(value)) {
                *err = "invalid shell env";
                return NULL;
            }
            env = value;
        } else if ((strcmp(key, "description") && strcmp(key, "affected_paths") &&
                    strcmp(key, "output_claims")) || !shell_metadata(key, value)) {
            goto invalid;
        }
    }

    char *cwd = NULL;
    if (dir && *dir) {
        cwd = lt_path(dir, false, false, err);
        if (!cwd) return NULL;
        struct stat st;
        if (stat(cwd, &st) || !S_ISDIR(st.st_mode)) {
            free(cwd);
            *err = "shell working_dir must be an existing directory";
            return NULL;
        }
    }

    // The host has already confirmed the exact arguments. This is not a sandbox.
    char *argv[] = {"/bin/sh", "-c", (char *)lt_str(args, "command"), NULL};
    char *out = NULL, *errors = NULL, *result = NULL;
    int status = 0;
    int rc = lt_exec(argv, cwd, env, NULL, seconds, 64 * 1024, &out, &errors, &status, err);
    free(cwd);
    if (!rc) {
        size_t nout = out ? strlen(out) : 0, nerr = errors ? strlen(errors) : 0;
        if (asprintf(&result, "%s%s%s%s%s%s%s\nexit_code: %d",
                nout ? "stdout:\n" : "", nout ? out : "", nout && out[nout - 1] != '\n' ? "\n" : "",
                nout && nerr ? "\n" : "", nerr ? "stderr:\n" : "", nerr ? errors : "",
                nerr && errors[nerr - 1] != '\n' ? "\n" : "", status) < 0) {
            result = NULL;
            *err = "could not format shell output";
        }
    }
    free(out);
    free(errors);
    return result;

invalid:
    *err = "invalid shell arguments";
    return NULL;
}
