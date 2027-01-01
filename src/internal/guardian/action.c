#define _GNU_SOURCE
#include "internal/guardian/guardian.h"
#include "internal/tools/local_tools.h"

#include <sys/stat.h>
#include <unistd.h>

static bool action_string(json_t *value, size_t min, size_t max, bool allow_nul)
{
    const char *text = json_string_value(value);
    size_t len = json_string_length(value);
    return text && len >= min && len <= max && (allow_nul || !memchr(text, 0, len));
}

static bool shell_metadata(const char *key, json_t *value)
{
    if (!strcmp(key, "description")) return action_string(value, 0, 4096, false);
    bool claims = !strcmp(key, "output_claims");
    if ((!claims && strcmp(key, "affected_paths")) ||
        !json_is_array(value) || json_array_size(value) > 128) return false;

    size_t i;
    json_t *entry;
    json_array_foreach(value, i, entry) {
        if (!claims) {
            if (!action_string(entry, 1, 4096, false)) return false;
        } else {
            if (!json_is_object(entry) || json_object_size(entry) != 2 ||
                !action_string(json_object_get(entry, "path"), 1, 4096, false) ||
                !action_string(json_object_get(entry, "kind"), 1, 11, false)) return false;
            const char *kind = tool_str(entry, "kind");
            if (strcmp(kind, "transform") && strcmp(kind, "generate") &&
                strcmp(kind, "materialize")) return false;
        }
    }
    return true;
}

static bool shell_arguments(json_t *args)
{
    if (!action_string(json_object_get(args, "command"), 1, 64 * 1024, false)) return false;
    for (void *it = json_object_iter(args); it; it = json_object_iter_next(args, it)) {
        const char *key = json_object_iter_key(it);
        json_t *value = json_object_iter_value(it);
        if (strlen(key) != json_object_iter_key_len(it)) return false;
        if (!strcmp(key, "command")) continue;
        if (!strcmp(key, "working_dir")) {
            if (!action_string(value, 0, 4096, false)) return false;
        } else if (!strcmp(key, "timeout_seconds")) {
            if (!json_is_integer(value) || json_integer_value(value) < 1 ||
                json_integer_value(value) > 3600) return false;
        } else if (!shell_metadata(key, value)) {
            return false;
        }
    }
    return true;
}

json_t *guardian_action(const char *name, json_t *args, const char **err)
{
    bool shell = name && !strcmp(name, "shell");
    bool write = name && !strcmp(name, "write_file");
    bool edit = name && !strcmp(name, "edit_file");
    if (!shell && !write && !edit) {
        *err = "guardian does not support this tool";
        return NULL;
    }
    if (!json_is_object(args)) goto invalid;

    const char *path;
    if (shell) {
        if (json_object_get(args, "env")) {
            *err = "guardian does not review shell env overrides";
            return NULL;
        }
        if (!shell_arguments(args)) goto invalid;
        path = tool_str(args, "working_dir");
    } else {
        if (!action_string(json_object_get(args, "path"), 1, SIZE_MAX, false)) goto invalid;
        if (write && !action_string(json_object_get(args, "content"), 0, 1024 * 1024, true))
            goto invalid;
        if (edit && (!action_string(json_object_get(args, "old_text"), 1, 256 * 1024, false) ||
                     !action_string(json_object_get(args, "new_text"), 0, 8 * 1024 * 1024, false)))
            goto invalid;
        path = tool_str(args, "path");
    }

    char *workdir = getcwd(NULL, 0);
    if (!workdir) {
        *err = "guardian could not resolve the current working directory";
        return NULL;
    }
    char *scope = shell ? tool_shell_directory(path && *path ? path : workdir, err) :
                         tool_path(path, true, write, err);
    if (!scope) {
        free(workdir);
        return NULL;
    }
    if (shell && path && *path) {
        struct stat st;
        if (stat(scope, &st) || !S_ISDIR(st.st_mode)) {
            free(scope);
            free(workdir);
            *err = "shell working_dir must be an existing directory";
            return NULL;
        }
    }

    // Preserve the exact input independently of the caller's argument object.
    json_t *arguments = json_deep_copy(args);
    json_t *action = arguments ? json_pack("{s:s,s:s,s:O,s:s,s:s,s:s}",
        "type", shell ? "shell" : "file", "tool", name, "arguments", arguments,
        "scope", scope, "workdir", shell ? scope : workdir,
        shell ? "command" : "path", shell ? tool_str(args,"command") : scope) : NULL;
    json_decref(arguments);
    free(scope);
    free(workdir);
    if (!action) *err = "guardian could not build the proposed action";
    return action;

invalid:
    *err = "invalid guardian action arguments";
    return NULL;
}
