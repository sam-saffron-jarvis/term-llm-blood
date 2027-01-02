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

static bool shell_metadata(json_t *args) {
    json_t *desc = json_object_get(args, "description"), *aff = json_object_get(args, "affected_paths"),
           *claims = json_object_get(args, "output_claims"), *entry;
    if (desc && !json_is_null(desc) && !shell_string(desc, 0, 4096)) return false;
    size_t i;
    if (aff && !json_is_null(aff)) {
        if (!json_is_array(aff) || json_array_size(aff) > 128) return false;
        json_array_foreach(aff, i, entry) if (!shell_string(entry, 1, 4096)) return false;
    }
    if (claims && !json_is_null(claims)) {
        if (!json_is_array(claims) || json_array_size(claims) > 128) return false;
        json_array_foreach(claims, i, entry) {
            const char *kind = tool_str(entry, "kind");
            if (!json_is_object(entry) || json_object_size(entry) != 2 ||
                !shell_string(json_object_get(entry, "path"), 1, 4096) || !kind ||
                (strcmp(kind, "transform") && strcmp(kind, "generate") && strcmp(kind, "materialize"))) return false;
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
    free(out); free(errors);
    return result;
}

// Only the validated command, cwd and environment cross into this worker.
// All registry lookups, path checks, Guardian and human prompts have already
// run on the foreground thread. No UI or approval state is shared.
struct cm_shell_job {
    pthread_t thread;
    _Atomic bool done, stop;
    bool raw, ok;
    uint64_t deadline;
    char *command, *cwd, *wire;
    json_t *env;
    int seconds;
};

static void *shell_worker(void *opaque) {
    struct cm_shell_job *job = opaque;
    if (job->deadline) cm_local_begin(job->deadline);
    cm_local_bind_cancel(&job->stop);
    ToolShellCapture capture;
    const char *error = NULL;
    int rc = tool_exec_capture_supervised_shell(job->command,job->cwd,job->env,job->seconds,
                                               50 * 1024,&capture,&error);
    char *text = rc ? NULL : shell_format(&capture,&error);
    bool stopped = cm_local_stop();
    cm_local_end();
    const char *msg = text ? text : error ? error : "Shell capture failed";
    if (job->raw) { job->ok = text != NULL; job->wire = text ? text : strdup(msg); }
    else { job->wire = cm_tool_reply(msg,!text,stopped); free(text); }
    atomic_store_explicit(&job->done,true,memory_order_release);
    return NULL;
}

static void shell_free(struct cm_shell_job *job) {
    free(job->command); free(job->cwd); json_decref(job->env); free(job->wire); free(job);
}

bool cm_shell_ready(const struct cm_shell_job *job) { return atomic_load_explicit(&job->done,memory_order_acquire); }
const char *cm_shell_reply(const struct cm_shell_job *job) {
    return cm_shell_ready(job) && job->wire ? job->wire : "{\"error\":\"outcome_unknown\"}";
}
void cm_shell_cancel(struct cm_shell_job *job) { if (job) atomic_store_explicit(&job->stop,true,memory_order_release); }
void cm_shell_close(struct cm_shell_job *job) { if (!job) return; pthread_join(job->thread,NULL); shell_free(job); }

static struct cm_shell_job *async_shell = NULL;
static bool async_armed = false;

char *tool_shell_async(const char *op, json_t *req, const char **err) {
    if (!op || !strcmp(op, "shell_arm")) {
        if (async_shell) { cm_shell_cancel(async_shell); cm_shell_close(async_shell); async_shell = NULL; }
        async_armed = op && json_is_true(json_object_get(req, "enabled"));
        return op ? strdup("ok") : NULL;
    }
    if (!async_shell) { *err = "idle"; return NULL; }
    if (!cm_shell_ready(async_shell)) { *err = "pending"; return NULL; }
    char *wire = async_shell->wire, *out = NULL;
    bool ok = async_shell->ok;
    async_shell->wire = NULL;
    cm_shell_close(async_shell); async_shell = NULL;
    if (!wire || asprintf(&out, "%c%s", ok ? '+' : '-', wire) < 0) { free(wire); *err = "out of memory"; return NULL; }
    free(wire);
    return out;
}

static char *shell_start(struct cm_shell_job **slot, const char *command,
                         char *cwd, json_t *env, int seconds, bool raw, const char **err) {
    struct cm_shell_job *job = calloc(1,sizeof *job);
    char *accepted = strdup("");
    if (!job) { free(cwd); goto fail; }
    job->cwd = cwd; job->command = strdup(command); job->env = json_deep_copy(env);
    job->seconds = seconds; job->raw = raw; job->deadline = raw ? 0 : cm_local_deadline_ms();
    atomic_init(&job->done,false); atomic_init(&job->stop,false);
    if (*slot || !accepted || !job->command || (env && !job->env) || cm_local_stop() ||
        pthread_create(&job->thread,NULL,shell_worker,job) != 0) {
        shell_free(job); goto fail;
    }
    *slot = job;
    return accepted;
fail:
    free(accepted);
    *err = raw ? "Cannot start shell capture" : "Cannot start Code Mode shell capture";
    return NULL;
}

TOOL_HANDLER(shell) {
    if (!json_is_object(args) || !shell_string(json_object_get(args, "command"), 1, 64 * 1024)) {
        *err = "shell requires a nonempty command of at most 64 KiB";
        return NULL;
    }
    int seconds = 30;
    json_t *ts = json_object_get(args, "timeout_seconds"), *wd = json_object_get(args, "working_dir"),
           *env = json_object_get(args, "env");
    if (ts && !json_is_null(ts)) {
        if (!json_is_integer(ts) || json_integer_value(ts) < 1 || json_integer_value(ts) > 3600) {
            *err = "shell timeout_seconds must be an integer from 1 to 3600";
            return NULL;
        }
        seconds = (int)json_integer_value(ts);
    }
    const char *dir = NULL;
    if (wd && !json_is_null(wd)) {
        if (!shell_string(wd, 0, 4096)) { *err = "invalid shell working_dir"; return NULL; }
        dir = json_string_value(wd);
    }
    if (env && !json_is_null(env)) {
        if (!shell_env(env)) { *err = "invalid shell env"; return NULL; }
    } else env = NULL;
    if (!shell_metadata(args)) { *err = "invalid shell arguments"; return NULL; }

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
    if (slot) return shell_start(slot,tool_str(args,"command"),cwd,env,seconds,false,err);
    if (async_armed) return shell_start(&async_shell,tool_str(args,"command"),cwd,env,seconds,true,err);
    ToolShellCapture capture;
    int rc = tool_exec_capture_shell(tool_str(args, "command"), cwd, env, seconds,
                                     50 * 1024, &capture, err);
    free(cwd);
    return rc ? NULL : shell_format(&capture, err);
}
