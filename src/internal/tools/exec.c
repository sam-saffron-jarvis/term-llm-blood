#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define TOOL_EXEC_BYTES (16u * 1024u * 1024u)
#define TOOL_EXEC_ENV_BYTES (64u * 1024u)

static bool tool_exec_shell(const char *path)
{
    return !strcmp(path, "/bin/sh") || !strcmp(path, "/usr/bin/sh");
}

static bool tool_exec_allowed(char *const argv[])
{
    if (!argv || !argv[0]) return false;
#ifdef __APPLE__
    if (!strcmp(argv[0], "/opt/homebrew/bin/rg") || !strcmp(argv[0], "/usr/local/bin/rg")) return true;
#endif
    if (tool_exec_shell(argv[0]) || !strcmp(argv[0], "/usr/bin/rg") ||
        !strcmp(argv[0], "/usr/bin/ffprobe")) return true;
    if (strcmp(argv[0], "/proc/self/exe") || !argv[1]) return false;
    if (!strcmp(argv[1], "image")) return true;
    if (!strncmp(argv[1], "--config=", 9))
        return argv[1][9] == '/' && argv[2] && !strcmp(argv[2], "image");
    return !strcmp(argv[1], "--config") && argv[2] && argv[2][0] == '/' &&
           argv[3] && !strcmp(argv[3], "image");
}

static void tool_exec_free_env(char **env)
{
    if (!env) return;
    for (size_t i = 0; env[i]; ++i) free(env[i]);
    free(env);
}

static bool tool_exec_env_name(const char *name, size_t len)
{
    if (!len || len > 128 || strlen(name) != len) return false;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = name[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              c == '_' || (i && c >= '0' && c <= '9'))) return false;
    }
    return strncmp(name, "LD_", 3) && strncmp(name, "BASH_FUNC_", 10) &&
           strcmp(name, "BASH_ENV") && strcmp(name, "ENV") && strcmp(name, "SHELLOPTS") &&
           strcmp(name, "BASHOPTS") && strcmp(name, "GCONV_PATH") &&
           strcmp(name, "GLIBC_TUNABLES") && strcmp(name, "LOCPATH") && strcmp(name, "NLSPATH");
}

static char **tool_exec_env(json_t *extra, bool shell, const char **err)
{
    static const char *const keys[] = {"PATH", "LANG"};
    static const char *const defaults[] = {"PATH=/usr/bin:/bin", "LANG=C.UTF-8"};
    size_t count = json_object_size(extra);
    if ((extra && !json_is_object(extra)) || count > 128 || (count && !shell)) {
        *err = "invalid subprocess environment";
        return NULL;
    }
    char **env = calloc(count + 3, sizeof *env);
    if (!env) goto oom;
    size_t i = 0, bytes = 0;
    for (size_t j = 0; j < 2; ++j) {
        if (json_object_get(extra, keys[j])) continue;
        if (!(env[i] = strdup(defaults[j]))) goto oom;
        ++i;
    }
    const char *key;
    size_t len;
    json_t *item;
    json_object_keylen_foreach(extra, key, len, item) {
        const char *value = json_string_value(item);
        size_t n = json_string_length(item);
        if (!tool_exec_env_name(key, len) || !value || n > TOOL_EXEC_ENV_BYTES ||
            strlen(value) != n || len + n + 2 > TOOL_EXEC_ENV_BYTES - bytes) {
            *err = "invalid subprocess environment";
            tool_exec_free_env(env);
            return NULL;
        }
        if (asprintf(&env[i], "%s=%s", key, value) < 0) {
            env[i] = NULL;
            goto oom;
        }
        bytes += len + n + 2;
        ++i;
    }
    return env;

oom:
    *err = "cannot allocate subprocess environment";
    tool_exec_free_env(env);
    return NULL;
}

static void tool_exec_close(int *fd)
{
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static int tool_exec_move_fd(int *fd)
{
    if (*fd < 0) return -1;
    if (*fd >= 3) return 0;
    int high = fcntl(*fd, F_DUPFD_CLOEXEC, 3);
    if (high < 0) return -1;
    close(*fd);
    *fd = high;
    return 0;
}

static int tool_exec_nonblock(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static int64_t tool_exec_millis(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) < 0) return -1;
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* Called after fork with signals blocked. Keep one CLOEXEC descriptor to
 * report setup/exec failure; do not run application code or use its stdio. */
static void tool_exec_child(char *const argv[], const char *cwd, char *const env[],
                          int in, int out, int errors, int report, bool new_session)
{
    struct sigaction sa = {.sa_handler = SIG_DFL};
    sigemptyset(&sa.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig)
        if (sig != SIGKILL && sig != SIGSTOP) (void)sigaction(sig, &sa, NULL);

    if ((new_session && setsid() < 0) || (cwd && chdir(cwd) < 0) || dup2(in, 0) < 0 ||
        dup2(out, 1) < 0 || dup2(errors, 2) < 0) goto fail;
    if (report != 3) {
        if (dup3(report, 3, O_CLOEXEC) < 0) goto fail;
        report = 3;
    }
    /* Fail closed if close_range is unavailable (Linux <5.9). */
    if (close_range(4, UINT_MAX, 0) < 0 || sigprocmask(SIG_SETMASK, &sa.sa_mask, NULL) < 0)
        goto fail;
    execve(argv[0], argv, env);
fail:
    (void)write(report, "!", 1);
    _exit(127);
}

/* The supervisor leads the command group itself. It never has to signal an
 * unowned/reused PID after the worker dies: it can only kill its own group.
 * Stay alive even after the command exits until the worker kills the group
 * and reaps its leader. Only the worker liveness/status socket stays open. */
static void tool_exec_supervise(char *const argv[], const char *cwd, char *const env[],
                               int in, int out, int errors, int report, int link)
{
    if (setsid() < 0) goto failed;
    struct pollfd alive = {link, POLLIN, 0};
    if (poll(&alive, 1, 0) != 0) _exit(127);
    pid_t command = fork();
    if (command < 0) goto failed;
    if (!command) tool_exec_child(argv, cwd, env, in, out, errors, report, false);
    if (dup2(link, STDIN_FILENO) < 0 || close_range(1, UINT_MAX, 0) < 0) goto abandoned;
    alive.fd = STDIN_FILENO;
    for (;;) {
        if (command > 0) {
            int status;
            pid_t finished = waitpid(command, &status, WNOHANG);
            if (finished == command) {
                command = 0;
                ssize_t sent;
                do { sent = send(STDIN_FILENO, &status, sizeof status, MSG_NOSIGNAL); }
                while (sent < 0 && errno == EINTR);
                if (sent != sizeof status) goto abandoned;
            } else if (finished < 0 && errno != EINTR) goto abandoned;
        }
        int ready = poll(&alive, 1, command > 0 ? 25 : -1);
        if (ready > 0 || (ready < 0 && errno != EINTR)) goto abandoned;
    }
 abandoned:
    (void)kill(0, SIGKILL);
    _exit(127);
 failed:
    (void)write(report, "!", 1);
    _exit(127);
}

/* Raw capture is never displayed here. Keep the capture bounded even if the
 * program writes forever; callers must escape output for terminal display. */
static int tool_exec_read(int *fd, char *dst, size_t *used, size_t limit, bool *truncated)
{
    char buf[8192];
    ssize_t n = read(*fd, buf, sizeof buf);
    if (n < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
    if (!n) {
        tool_exec_close(fd);
        return 0;
    }
    size_t copy = (size_t)n < limit - *used ? (size_t)n : limit - *used;
    for (size_t i = 0; i < copy; ++i) dst[*used + i] = buf[i] ? buf[i] : '?';
    if (truncated && copy < (size_t)n) *truncated = true;
    *used += copy;
    return 0;
}

void tool_exec_fd_path(int fd, char path[PATH_MAX])
{
#ifdef __APPLE__
    // Darwin cannot execute a descriptor. The name is resolved from the pinned
    // inode, in a directory only this user or root can change.
    struct stat pinned, named;
    if (fd < 0 || fcntl(fd, F_GETPATH, path) < 0 || fstat(fd, &pinned) < 0 || lstat(path, &named) < 0 ||
        pinned.st_dev != named.st_dev || pinned.st_ino != named.st_ino) path[0] = '\0';
#else
    snprintf(path, PATH_MAX, "/proc/%ld/fd/%d", (long)getpid(), fd);
#endif
}

/* The terminal watcher belongs to the calling UI thread. Poll without
 * consuming it: Blood still decides how an external cancellation exits. */
static _Thread_local int terminal_watch = -1;
static bool private_scope;
static _Thread_local bool force_supervisor;

void tool_exec_private_scope(void)
{
    private_scope = true;
}

void tool_exec_watch_terminal(int fd)
{
    terminal_watch = fd;
}

static bool tool_exec_stopping(const ToolShellCapture *shell)
{
    if (cm_local_stop()) return true;
    if (!shell || terminal_watch < 0) return false;
    struct pollfd signal = {terminal_watch, POLLIN, 0};
    return poll(&signal, 1, 0) > 0;
}

static int exec_checked(int profile_fd,char *const argv[], const char *cwd, json_t *env, const char *input,
            int seconds, size_t limit, char **out, char **errors, int *status,
            ToolShellCapture *shell, ToolExecStopLine stop_line, void *stop_context, const char **err)
{
    bool supervised = private_scope || force_supervisor;
    *out = *errors = NULL;
    *status = -1;
    if (!shell && cm_local_stop()) {
        *err = "subprocess cancelled";
        return -1;
    }
    size_t input_len = input ? strnlen(input, TOOL_EXEC_BYTES + 1u) : 0;
    // Only the installed-profile handler may supply a checked, pinned inode.
    // The parent holds it open until the captured subprocess is reaped.
    char path[PATH_MAX];
    tool_exec_fd_path(profile_fd,path);
    bool approved = profile_fd >= 0 ? *path && argv && argv[0] && !strcmp(argv[0],path) : tool_exec_allowed(argv);
    if (!approved || (cwd && cwd[0] != '/') || seconds <= 0 || seconds > 3600 ||
        limit > TOOL_EXEC_BYTES || input_len > TOOL_EXEC_BYTES) {
        *err = "invalid subprocess request";
        return -1;
    }
    char **child_env = tool_exec_env(env, tool_exec_shell(argv[0]), err);
    if (!child_env) return -1;
    if (!strcmp(argv[0],"/proc/self/exe")) {
        // Preserve only config discovery for the image command, never forward
        // ambient tokens or proxy variables to model-selected commands.
        char **larger = realloc(child_env,5 * sizeof *larger);
        if (!larger) { tool_exec_free_env(child_env); *err="out of memory";return -1; }
        child_env=larger;
        const char *keys[]={"HOME","XDG_CONFIG_HOME"};
        size_t used=2;
        for(size_t i=0;i<2;i++) {
            const char *value=getenv(keys[i]);
            if(!value || !*value)continue;
            char *entry=NULL;
            if(asprintf(&entry,"%s=%s",keys[i],value)<0) {tool_exec_free_env(child_env);*err="out of memory";return -1;}
            child_env[used++]=entry;child_env[used]=NULL;
        }
    }
    size_t err_limit = stop_line && limit > 64 * 1024 ? 64 * 1024 : limit;
    char *text = malloc(limit + 1), *diagnostic = malloc(err_limit + 1);
    int in[2] = {-1, -1}, rd[3][2] = {{-1, -1}, {-1, -1}, {-1, -1}};
    int monitor[2] = {-1, -1};
    pid_t pid = -1;
    int rc = -1, code = 0;
    size_t status_bytes = 0;
    bool exited = false, timed_out = false, group_killed = false, output_limited = false;
    size_t used[2] = {0, 0}, sent = 0, complete = 0, scanned = 0;
    *err = "cannot start subprocess";
    if (!text || !diagnostic) goto done;
    if (input_len) {
        if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, in) < 0 ||
            tool_exec_move_fd(&in[0]) || tool_exec_move_fd(&in[1]) ||
            shutdown(in[0], SHUT_WR) || shutdown(in[1], SHUT_RD) || tool_exec_nonblock(in[1])) goto done;
    } else {
        in[0] = open("/dev/null", O_RDONLY | O_CLOEXEC | O_NOCTTY);
        if (tool_exec_move_fd(&in[0])) goto done;
    }
    for (size_t i = 0; i < 3; ++i)
        if (pipe2(rd[i], O_CLOEXEC) < 0 || tool_exec_move_fd(&rd[i][0]) ||
            tool_exec_move_fd(&rd[i][1]) || tool_exec_nonblock(rd[i][0])) goto done;

    if (supervised && (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, monitor) < 0 ||
        tool_exec_move_fd(&monitor[0]) || tool_exec_move_fd(&monitor[1]) || tool_exec_nonblock(monitor[0]))) goto done;

    int64_t start = tool_exec_millis();
    if (start < 0) goto done;
    int64_t deadline = start + (int64_t)seconds * 1000;
    uint64_t scoped_deadline = cm_local_deadline_ms();
    if (scoped_deadline && scoped_deadline < (uint64_t)deadline)
        deadline = (int64_t)scoped_deadline;
    sigset_t all, previous;
    sigfillset(&all);
    if (pthread_sigmask(SIG_SETMASK, &all, &previous)) goto done;
    // Check while signals are blocked so a pending stop can prevent launch.
    if (tool_exec_stopping(shell)) {
        (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
        goto stopped;
    }
    pid = fork();
    if (!pid) {
        if (supervised) {
            close(monitor[0]);
            tool_exec_supervise(argv, cwd, child_env, in[0], rd[0][1], rd[1][1], rd[2][1], monitor[1]);
        }
        tool_exec_child(argv, cwd, child_env, in[0], rd[0][1], rd[1][1], rd[2][1], true);
    }
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (pid < 0) goto done;
    tool_exec_close(&monitor[1]);
    tool_exec_close(&in[0]);
    for (size_t i = 0; i < 3; ++i) tool_exec_close(&rd[i][1]);

    *err = "cannot read subprocess result";
    for (;;) {
        if (tool_exec_stopping(shell)) goto stopped;
        if (!exited) {
            siginfo_t info = {0};
            if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
                if (errno == ECHILD) pid = -1; // no longer our process to signal
                if (errno != EINTR) goto done;
            } else if ((exited = info.si_pid != 0)) {
                if (supervised) { *err = "subprocess supervisor stopped before reporting status"; goto done; }
                // Hold the leader unreaped until after killing the group.
                (void)kill(-pid, SIGKILL);
                group_killed = true;
                tool_exec_close(&in[1]);
            }
        }
        if (exited && rd[0][0] < 0 && rd[1][0] < 0 && rd[2][0] < 0) break;
        int64_t now = tool_exec_millis();
        if (now < 0) goto done;
        if (now >= deadline) {
            timed_out = true;
            break;
        }
        int delay = deadline - now < 50 ? (int)(deadline - now) : 50;
        struct pollfd fds[] = {{rd[0][0], POLLIN, 0}, {rd[1][0], POLLIN, 0},
                              {rd[2][0], POLLIN, 0}, {in[1], POLLOUT, 0},
                              {status_bytes < sizeof code ? monitor[0] : -1, POLLIN, 0}};
        if (poll(fds, 5, delay) < 0) {
            if (errno == EINTR) continue;
            goto done;
        }
        if (tool_exec_stopping(shell)) goto stopped;
        if (fds[2].revents) {
            char report;
            ssize_t n = read(rd[2][0], &report, 1);
            if (!n) tool_exec_close(&rd[2][0]);
            else if (n > 0) {
                *err = "cannot launch subprocess executable";
                goto done;
            } else if (errno != EAGAIN && errno != EINTR) goto done;
        }
        if (fds[4].revents) {
            ssize_t n = read(monitor[0], (char *)&code + status_bytes, sizeof code - status_bytes);
            if (n > 0) {
                status_bytes += (size_t)n;
                if (status_bytes == sizeof code) {
                    exited = true;
                    // The still-unreaped supervisor owns the group, including
                    // any background processes that kept the streams open.
                    (void)kill(-pid, SIGKILL);
                    group_killed = true;
                    tool_exec_close(&in[1]);
                }
            } else if (!n || (errno != EAGAIN && errno != EINTR)) goto done;
        }
        bool overflow = false;
        bool *stdout_limit = shell ? &shell->truncated[0] : stop_line ? &overflow : NULL;
        if ((fds[0].revents && tool_exec_read(&rd[0][0], text, &used[0], limit, stdout_limit)) ||
            (fds[1].revents && tool_exec_read(&rd[1][0], diagnostic, &used[1], err_limit, shell ? &shell->truncated[1] : NULL))) goto done;
        if (stop_line && scanned < used[0]) {
            const char *nl;
            while ((nl = memchr(text + scanned, '\n', used[0] - scanned))) {
                const char *start = text + complete;
                if (stop_line(start, (size_t)(nl - start), stop_context)) {
                    output_limited = true;
                    break;
                }
                scanned = complete = (size_t)(nl - text) + 1;
            }
            scanned = used[0];
        }
        if (overflow || output_limited) {
            output_limited = true;
            used[0] = complete;
            break;
        }
        if (fds[3].revents) {
            ssize_t n = send(in[1], input + sent, input_len - sent, MSG_NOSIGNAL);
            if (n > 0) {
                sent += (size_t)n;
                if (sent == input_len) tool_exec_close(&in[1]);
            } else if (n == 0 || errno == EPIPE || errno == ECONNRESET) tool_exec_close(&in[1]);
            else if (errno != EAGAIN && errno != EINTR) goto done;
        }
    }
    if (!group_killed) {
        (void)kill(pid, SIGKILL); // also covers timeout before setsid()
        (void)kill(-pid, SIGKILL);
        group_killed = true;
    }
    int leader_status;
    pid_t waited;
    do { waited = waitpid(pid, &leader_status, 0); } while (waited < 0 && errno == EINTR);
    pid = -1;
    if (waited < 0) goto done;
    if (!supervised) code = leader_status;
    if (cm_local_stop()) goto stopped;

    if (shell) shell->timed_out = timed_out;
    *status = output_limited ? 0 : timed_out ? 124 : WIFEXITED(code) ? WEXITSTATUS(code) :
              shell ? -1 : WIFSIGNALED(code) ? 128 + WTERMSIG(code) : 125;

 captured:
    text[used[0]] = diagnostic[used[1]] = '\0';
    *out = text;
    *errors = diagnostic;
    *err = NULL;
    rc = 0;
    goto done;

 stopped:
    if (shell) {
        shell->canceled = !scoped_deadline || tool_exec_millis() < (int64_t)scoped_deadline;
        shell->timed_out = !shell->canceled;
        goto captured;
    }
    *err = "subprocess cancelled";
 done:
    tool_exec_close(&in[0]);
    tool_exec_close(&in[1]);
    for (size_t i = 0; i < 3; ++i) {
        tool_exec_close(&rd[i][0]);
        tool_exec_close(&rd[i][1]);
    }
    if (pid > 0) {
        if (!group_killed) {
            (void)kill(pid, SIGKILL);
            (void)kill(-pid, SIGKILL);
        }
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    }
    tool_exec_close(&monitor[1]);
    tool_exec_close(&monitor[0]);
    if (rc) {
        free(text);
        free(diagnostic);
    }
    tool_exec_free_env(child_env);
    return rc;
}

int tool_exec(char *const argv[],const char *cwd,json_t *env,const char *input,
            int seconds,size_t limit,char **out,char **errors,int *status,const char **err) {
    return exec_checked(-1,argv,cwd,env,input,seconds,limit,out,errors,status,NULL,NULL,NULL,err);
}
int tool_exec_lines(char *const argv[],const char *cwd,int seconds,size_t limit,
                    ToolExecStopLine stop_line,void *context,char **out,char **errors,int *status,const char **err) {
    return exec_checked(-1,argv,cwd,NULL,NULL,seconds,limit,out,errors,status,NULL,stop_line,context,err);
}

int tool_exec_profile(int fd,char *const argv[],int seconds,size_t limit,
                    char **out,char **errors,int *status,const char **err) {
    return exec_checked(fd,argv,NULL,NULL,NULL,seconds,limit,out,errors,status,NULL,NULL,NULL,err);
}

int tool_exec_capture_shell(const char *command,const char *cwd,json_t *env,int seconds,
                            size_t limit,ToolShellCapture *capture,const char **err) {
    *capture = (ToolShellCapture){0};
    char *argv[] = {"/bin/sh", "-c", (char *)command, NULL};
    return exec_checked(-1,argv,cwd,env,NULL,seconds,limit,&capture->out,&capture->errors,
                        &capture->status,capture,NULL,NULL,err);
}

int tool_exec_capture_supervised_shell(const char *command,const char *cwd,json_t *env,int seconds,
                                       size_t limit,ToolShellCapture *capture,const char **err) {
    force_supervisor = true;
    int rc = tool_exec_capture_shell(command,cwd,env,seconds,limit,capture,err);
    force_supervisor = false;
    return rc;
}
