#define _GNU_SOURCE
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"

#include <pthread.h>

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
            const char *kind = tool_str(entry, "kind");
            if (strcmp(kind, "transform") && strcmp(kind, "generate") &&
                strcmp(kind, "materialize")) return false;
        }
    }
    return true;
}

static char *shell_format(const ToolShellCapture *capture, const char **err) {
    char *out = capture->out, *errors = capture->errors, *result = NULL;
    size_t nout = strlen(out), nerr = strlen(errors);
    const char *interrupted = capture->timed_out ? "[Command timed out]\n\n" :
                              capture->canceled ? "[Command canceled]\n\n" : "";
    char status[48] = "";
    if (!*interrupted) snprintf(status, sizeof status, "\nexit_code: %d", capture->status);
    const char *truncated = capture->truncated[0] || capture->truncated[1] ?
                            "\n\n[Output truncated due to size limit]" : "";
    if (asprintf(&result, "%s%s%s%s%s%s%s%s%s%s", interrupted,
                 nout ? "stdout:\n" : "", out, nout && out[nout - 1] != '\n' ? "\n" : "",
                 nout && nerr ? "\n" : "", nerr ? "stderr:\n" : "", errors,
                 nerr && errors[nerr - 1] != '\n' ? "\n" : "", status, truncated) < 0) {
        result = NULL;
        *err = "could not format shell output";
    }
    free(out);
    free(errors);
    return result;

}

// Only the validated command, cwd and environment cross into this worker.
// All registry lookups, path checks, Guardian and human prompts have already
// run on the foreground thread. No UI or approval state is shared.
struct cm_shell_job {
    pthread_t thread;
    _Atomic bool done;
    _Atomic bool stop;
    uint64_t deadline;
    char *command;
    char *cwd;
    json_t *env;
    int seconds;
    char *wire;
};

static void *shell_worker(void *opaque) {
    struct cm_shell_job *job = opaque;
    cm_local_begin(job->deadline);
    cm_local_bind_cancel(&job->stop);
    ToolShellCapture capture;
    const char *error = NULL;
    int rc = tool_exec_capture_supervised_shell(job->command,job->cwd,job->env,job->seconds,
                                               50 * 1024,&capture,&error);
    char *text = rc ? NULL : shell_format(&capture,&error);
    bool stopped = cm_local_stop();
    cm_local_end();
    job->wire = cm_tool_reply(text ? text : error ? error : "Shell capture failed",!text,stopped);
    free(text);
    atomic_store_explicit(&job->done,true,memory_order_release);
    return NULL;
}

static void shell_free(struct cm_shell_job *job) {
    free(job->command);
    free(job->cwd);
    json_decref(job->env);
    free(job->wire);
    free(job);
}

bool cm_shell_ready(const struct cm_shell_job *job) {
    return atomic_load_explicit(&job->done,memory_order_acquire);
}

const char *cm_shell_reply(const struct cm_shell_job *job) {
    return cm_shell_ready(job) && job->wire ? job->wire : "{\"error\":\"outcome_unknown\"}";
}

void cm_shell_cancel(struct cm_shell_job *job) {
    if (job) atomic_store_explicit(&job->stop,true,memory_order_release);
}

void cm_shell_close(struct cm_shell_job *job) {
    if (!job) return;
    pthread_join(job->thread,NULL);
    shell_free(job);
}

static char *shell_start(struct cm_shell_job **slot, const char *command,
                         char *cwd, json_t *env, int seconds, const char **err) {
    struct cm_shell_job *job = calloc(1,sizeof *job);
    char *accepted = strdup("");
    if (!job) { free(cwd); goto fail; }
    job->cwd = cwd;
    job->command = strdup(command);
    job->env = json_deep_copy(env);
    job->seconds = seconds;
    job->deadline = cm_local_deadline_ms();
    atomic_init(&job->done,false);
    atomic_init(&job->stop,false);
    if (*slot || !accepted || !job->command || (env && !job->env) || cm_local_stop() ||
        pthread_create(&job->thread,NULL,shell_worker,job) != 0) {
        shell_free(job);
        goto fail;
    }
    *slot = job;
    return accepted;
fail:
    free(accepted);
    *err = "Cannot start Code Mode shell capture";
    return NULL;
}

TOOL_HANDLER(shell) {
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
            if (json_is_null(value)) continue; // Go's nil map has no overrides.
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
    if ((dir && *dir) || tool_workspace_chat_bound()) {
        cwd = tool_shell_directory(dir && *dir ? dir : ".", err);
        if (!cwd) return NULL;
        struct stat st;
        if (stat(cwd, &st) || !S_ISDIR(st.st_mode)) {
            free(cwd);
            *err = "shell working_dir must be an existing directory";
            return NULL;
        }
    }

    // The host has already confirmed the exact arguments. This is not a sandbox.
    struct cm_shell_job **slot = cm_bridge_shell_slot();
    if (slot) return shell_start(slot,tool_str(args,"command"),cwd,env,seconds,err);
    ToolShellCapture capture;
    int rc = tool_exec_capture_shell(tool_str(args, "command"), cwd, env, seconds,
                                     50 * 1024, &capture, err);
    free(cwd);
    if (rc) return NULL;

    return shell_format(&capture, err);

invalid:
    *err = "invalid shell arguments";
    return NULL;
}
