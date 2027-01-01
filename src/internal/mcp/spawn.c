#define _GNU_SOURCE
#include "internal/mcp/mcp.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char *mp_spawn_string(json_t *value)
{
    const char *str = json_string_value(value);
    return str && strlen(str) == json_string_length(value) ? str : NULL;
}

static char **mp_spawn_env(json_t *config, const char **err)
{
    static const char *const inherited[] = {"PATH", "HOME", "XDG_CONFIG_HOME", "LANG"};
    const size_t count = sizeof inherited / sizeof inherited[0];
    json_t *extra = json_object_get(config, "env");
    if (extra && !json_is_object(extra)) {
        *err = "invalid MCP stdio environment";
        return NULL;
    }
    char **env = calloc(count + json_object_size(extra) + 1, sizeof *env);
    if (!env) {
        *err = "cannot allocate MCP stdio environment";
        return NULL;
    }
    size_t i = 0;
    for (size_t j = 0; j < count; j++) {
        const char *key = inherited[j];
        const char *value = getenv(key);
        if (value && !json_object_get(extra, key)) {
            if (asprintf(&env[i], "%s=%s", key, value) < 0)
                goto oom;
            i++;
        }
    }
    const char *key;
    size_t len;
    json_t *item;
    json_object_keylen_foreach(extra, key, len, item) {
        const char *value = mp_spawn_string(item);
        if (!len || strlen(key) != len || strchr(key, '=') || !value) {
            *err = "invalid MCP stdio environment";
            goto fail;
        }
        char *expanded = mp_expand(value, err);
        if (!expanded)
            goto fail;
        int rc = asprintf(&env[i], "%s=%s", key, expanded);
        free(expanded);
        if (rc < 0)
            goto oom;
        i++;
    }
    return env;

oom:
    *err = "cannot allocate MCP stdio environment";
fail:
    while (i)
        free(env[--i]);
    free(env);
    return NULL;
}

/* Keep the pipe ends away from the descriptors used by the spawn actions,
 * even if the caller started with one or more standard streams closed. */
static int mp_spawn_pipe(int fds[2])
{
    if (pipe2(fds, O_CLOEXEC) < 0)
        return -1;
    for (size_t i = 0; i < 2; i++) {
        if (fds[i] < 3) {
            int fd = fcntl(fds[i], F_DUPFD_CLOEXEC, 3);
            if (fd < 0)
                return -1;
            close(fds[i]);
            fds[i] = fd;
        }
    }
    return 0;
}

static int mp_spawn_nonblock(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

#ifdef __APPLE__
#define MP_SPAWN_CLOSE POSIX_SPAWN_CLOEXEC_DEFAULT
#else
#define MP_SPAWN_CLOSE 0
#endif

int mp_stdio_start(Mp *s, const char **err)
{
    if (s->pid > 0) {
        *err = "MCP stdio server is already started";
        return -1;
    }
    const char *command = mp_spawn_string(json_object_get(s->config, "command"));
    json_t *args = json_object_get(s->config, "args");
    if (!command || !*command || (args && !json_is_array(args))) {
        *err = "invalid MCP stdio command or arguments";
        return -1;
    }
    size_t argc = json_array_size(args);
    char **argv = calloc(argc + 2, sizeof *argv);
    if (!argv) {
        *err = "cannot allocate MCP stdio arguments";
        return -1;
    }
    argv[0] = (char *)command;
    for (size_t i = 0; i < argc; i++) {
        argv[i + 1] = (char *)mp_spawn_string(json_array_get(args, i));
        if (!argv[i + 1]) {
            free(argv);
            *err = "invalid MCP stdio arguments";
            return -1;
        }
    }
    char **env = mp_spawn_env(s->config, err);
    if (!env) {
        free(argv);
        return -1;
    }

    int in[2] = {-1, -1}, out[2] = {-1, -1};
    int result = -1;
    posix_spawn_file_actions_t files;
    posix_spawnattr_t attr;
    *err = "cannot start MCP stdio server";
    if (mp_spawn_pipe(in) || mp_spawn_pipe(out) ||
        mp_spawn_nonblock(in[1]) || mp_spawn_nonblock(out[0]) ||
        posix_spawn_file_actions_init(&files))
        goto done;
    if (posix_spawn_file_actions_adddup2(&files, in[0], STDIN_FILENO) ||
        posix_spawn_file_actions_adddup2(&files, out[1], STDOUT_FILENO) ||
        posix_spawn_file_actions_addopen(&files, STDERR_FILENO, "/dev/null", O_WRONLY, 0) ||
#ifndef __APPLE__ /* POSIX_SPAWN_CLOEXEC_DEFAULT below closes the rest */
        posix_spawn_file_actions_addclosefrom_np(&files, 3) ||
#endif
        posix_spawnattr_init(&attr))
        goto done_files;

    sigset_t empty, defaults;
    sigemptyset(&empty);
    sigemptyset(&defaults);
    sigaddset(&defaults, SIGPIPE);
    sigaddset(&defaults, SIGINT);
    sigaddset(&defaults, SIGTERM);
    sigaddset(&defaults, SIGCHLD);
    pid_t pid;
    if (!posix_spawnattr_setpgroup(&attr, 0) &&
        !posix_spawnattr_setsigmask(&attr, &empty) &&
        !posix_spawnattr_setsigdefault(&attr, &defaults) &&
        !posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGMASK |
                                        POSIX_SPAWN_SETSIGDEF | MP_SPAWN_CLOSE) &&
        !posix_spawnp(&pid, command, &files, &attr, argv, env)) {
        s->pid = pid;
        s->wr = in[1];
        s->rd = out[0];
        in[1] = out[0] = -1;
        *err = NULL;
        result = 0;
    }
    posix_spawnattr_destroy(&attr);
done_files:
    posix_spawn_file_actions_destroy(&files);
done:
    for (size_t i = 0; i < 2; i++) {
        if (in[i] >= 0) close(in[i]);
        if (out[i] >= 0) close(out[i]);
    }
    for (size_t i = 0; env[i]; i++)
        free(env[i]);
    free(env);
    free(argv);
    return result;
}

/* Retain the leader as a zombie until all group signals have been sent so its
 * process group ID cannot be recycled, even if it exited before descendants. */
static int mp_spawn_wait(pid_t pid, int ticks, bool reap)
{
    for (int i = 0; i <= ticks; i++) {
        siginfo_t info = {0};
        if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | (reap ? 0 : WNOWAIT)) < 0) {
            if (errno != EINTR)
                return -1;
        } else if (info.si_pid) {
            return 1;
        }
        if (i != ticks) {
            const struct timespec delay = {.tv_nsec = 10000000};
            nanosleep(&delay, NULL);
        }
    }
    return 0;
}

void mp_stdio_close(Mp *s)
{
    if (s->wr >= 0) close(s->wr);
    if (s->rd >= 0) close(s->rd);
    s->wr = s->rd = -1;
    free(s->pending);
    s->pending = NULL;
    s->used = 0;

    pid_t pid = s->pid;
    s->pid = 0;
    if (pid <= 0 || mp_spawn_wait(pid, 5, false) < 0)
        return;
    kill(-pid, SIGTERM);
    if (mp_spawn_wait(pid, 15, false) < 0)
        return;
    kill(-pid, SIGKILL);
    mp_spawn_wait(pid, 20, true);
}
