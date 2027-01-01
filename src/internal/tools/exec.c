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

#define LT_EXEC_BYTES (16u * 1024u * 1024u)
#define LT_EXEC_ENV_BYTES (64u * 1024u)

static bool lt_exec_shell(const char *path)
{
    return !strcmp(path, "/bin/sh") || !strcmp(path, "/usr/bin/sh");
}

static bool lt_exec_allowed(char *const argv[])
{
    if (!argv || !argv[0]) return false;
    if (lt_exec_shell(argv[0]) || !strcmp(argv[0], "/usr/bin/rg") ||
        !strcmp(argv[0], "/usr/bin/ffprobe")) return true;
    if (strcmp(argv[0], "/proc/self/exe") || !argv[1]) return false;
    if (!strcmp(argv[1], "image")) return true;
    if (!strncmp(argv[1], "--config=", 9))
        return argv[1][9] == '/' && argv[2] && !strcmp(argv[2], "image");
    return !strcmp(argv[1], "--config") && argv[2] && argv[2][0] == '/' &&
           argv[3] && !strcmp(argv[3], "image");
}

static void lt_exec_free_env(char **env)
{
    if (!env) return;
    for (size_t i = 0; env[i]; ++i) free(env[i]);
    free(env);
}

static bool lt_exec_env_name(const char *name, size_t len)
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

static char **lt_exec_env(json_t *extra, bool shell, const char **err)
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
        if (!lt_exec_env_name(key, len) || !value || n > LT_EXEC_ENV_BYTES ||
            strlen(value) != n || len + n + 2 > LT_EXEC_ENV_BYTES - bytes) {
            *err = "invalid subprocess environment";
            lt_exec_free_env(env);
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
    lt_exec_free_env(env);
    return NULL;
}

static void lt_exec_close(int *fd)
{
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static int lt_exec_move_fd(int *fd)
{
    if (*fd < 0) return -1;
    if (*fd >= 3) return 0;
    int high = fcntl(*fd, F_DUPFD_CLOEXEC, 3);
    if (high < 0) return -1;
    close(*fd);
    *fd = high;
    return 0;
}

static int lt_exec_nonblock(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static int64_t lt_exec_millis(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) < 0) return -1;
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* Called after fork with signals blocked. Keep one CLOEXEC descriptor to
 * report setup/exec failure; do not run application code or use its stdio. */
static void lt_exec_child(char *const argv[], const char *cwd, char *const env[],
                          int in, int out, int errors, int report)
{
    struct sigaction sa = {.sa_handler = SIG_DFL};
    sigemptyset(&sa.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig)
        if (sig != SIGKILL && sig != SIGSTOP) (void)sigaction(sig, &sa, NULL);

    if (setsid() < 0 || (cwd && chdir(cwd) < 0) || dup2(in, 0) < 0 ||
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

/* Raw capture is never displayed here. Keep the capture bounded even if the
 * program writes forever; callers must escape output for terminal display. */
static int lt_exec_read(int *fd, char *dst, size_t *used, size_t limit)
{
    char buf[8192];
    ssize_t n = read(*fd, buf, sizeof buf);
    if (n < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
    if (!n) {
        lt_exec_close(fd);
        return 0;
    }
    size_t copy = (size_t)n < limit - *used ? (size_t)n : limit - *used;
    for (size_t i = 0; i < copy; ++i) dst[*used + i] = buf[i] ? buf[i] : '?';
    *used += copy;
    return 0;
}

void lt_exec_fd_path(int fd, char path[PATH_MAX])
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

static int exec_checked(int profile_fd,char *const argv[], const char *cwd, json_t *env, const char *input,
            int seconds, size_t limit, char **out, char **errors, int *status, const char **err)
{
    *out = *errors = NULL;
    *status = -1;
    if (cm_local_stop()) {
        *err = "subprocess cancelled";
        return -1;
    }
    size_t input_len = input ? strnlen(input, LT_EXEC_BYTES + 1u) : 0;
    // Only the installed-profile handler may supply a checked, pinned inode.
    // The parent holds it open until the captured subprocess is reaped.
    char path[PATH_MAX];
    lt_exec_fd_path(profile_fd,path);
    bool approved = profile_fd >= 0 ? *path && argv && argv[0] && !strcmp(argv[0],path) : lt_exec_allowed(argv);
    if (!approved || (cwd && cwd[0] != '/') || seconds <= 0 || seconds > 3600 ||
        limit > LT_EXEC_BYTES || input_len > LT_EXEC_BYTES) {
        *err = "invalid subprocess request";
        return -1;
    }
    char **child_env = lt_exec_env(env, lt_exec_shell(argv[0]), err);
    if (!child_env) return -1;
    if (!strcmp(argv[0],"/proc/self/exe")) {
        // Preserve only config discovery for the image command, never forward
        // ambient tokens or proxy variables to model-selected commands.
        char **larger = realloc(child_env,5 * sizeof *larger);
        if (!larger) { lt_exec_free_env(child_env); *err="out of memory";return -1; }
        child_env=larger;
        const char *keys[]={"HOME","XDG_CONFIG_HOME"};
        size_t used=2;
        for(size_t i=0;i<2;i++) {
            const char *value=getenv(keys[i]);
            if(!value || !*value)continue;
            char *entry=NULL;
            if(asprintf(&entry,"%s=%s",keys[i],value)<0) {lt_exec_free_env(child_env);*err="out of memory";return -1;}
            child_env[used++]=entry;child_env[used]=NULL;
        }
    }
    char *text = malloc(limit + 1), *diagnostic = malloc(limit + 1);
    int in[2] = {-1, -1}, rd[3][2] = {{-1, -1}, {-1, -1}, {-1, -1}};
    pid_t pid = -1;
    int rc = -1, code;
    bool exited = false, timed_out = false, group_killed = false;
    size_t used[2] = {0, 0}, sent = 0;
    *err = "cannot start subprocess";
    if (!text || !diagnostic) goto done;
    if (input_len) {
        if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, in) < 0 ||
            lt_exec_move_fd(&in[0]) || lt_exec_move_fd(&in[1]) ||
            shutdown(in[0], SHUT_WR) || shutdown(in[1], SHUT_RD) || lt_exec_nonblock(in[1])) goto done;
    } else {
        in[0] = open("/dev/null", O_RDONLY | O_CLOEXEC | O_NOCTTY);
        if (lt_exec_move_fd(&in[0])) goto done;
    }
    for (size_t i = 0; i < 3; ++i)
        if (pipe2(rd[i], O_CLOEXEC) < 0 || lt_exec_move_fd(&rd[i][0]) ||
            lt_exec_move_fd(&rd[i][1]) || lt_exec_nonblock(rd[i][0])) goto done;

    int64_t start = lt_exec_millis();
    if (start < 0) goto done;
    int64_t deadline = start + (int64_t)seconds * 1000;
    uint64_t scoped_deadline = cm_local_deadline_ms();
    if (scoped_deadline && scoped_deadline < (uint64_t)deadline)
        deadline = (int64_t)scoped_deadline;
    sigset_t all, previous;
    sigfillset(&all);
    if (pthread_sigmask(SIG_SETMASK, &all, &previous)) goto done;
    // Check while signals are blocked so a pending stop can prevent launch.
    if (cm_local_stop()) {
        (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
        goto stopped;
    }
    pid = fork();
    if (!pid) lt_exec_child(argv, cwd, child_env, in[0], rd[0][1], rd[1][1], rd[2][1]);
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (pid < 0) goto done;
    lt_exec_close(&in[0]);
    for (size_t i = 0; i < 3; ++i) lt_exec_close(&rd[i][1]);

    *err = "cannot read subprocess result";
    for (;;) {
        if (cm_local_stop()) goto stopped;
        if (!exited) {
            siginfo_t info = {0};
            if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
                if (errno == ECHILD) pid = -1; // no longer our process to signal
                if (errno != EINTR) goto done;
            } else if ((exited = info.si_pid != 0)) {
                // Hold the leader unreaped until after killing the group.
                (void)kill(-pid, SIGKILL);
                group_killed = true;
                lt_exec_close(&in[1]);
            }
        }
        if (exited && rd[0][0] < 0 && rd[1][0] < 0 && rd[2][0] < 0) break;
        int64_t now = lt_exec_millis();
        if (now < 0) goto done;
        if (now >= deadline) {
            timed_out = true;
            break;
        }
        int delay = deadline - now < 50 ? (int)(deadline - now) : 50;
        struct pollfd fds[] = {{rd[0][0], POLLIN, 0}, {rd[1][0], POLLIN, 0},
                              {rd[2][0], POLLIN, 0}, {in[1], POLLOUT, 0}};
        if (poll(fds, 4, delay) < 0) {
            if (errno == EINTR) continue;
            goto done;
        }
        if (cm_local_stop()) goto stopped;
        if (fds[2].revents) {
            char report;
            ssize_t n = read(rd[2][0], &report, 1);
            if (!n) lt_exec_close(&rd[2][0]);
            else if (n > 0) {
                *err = "cannot launch subprocess executable";
                goto done;
            } else if (errno != EAGAIN && errno != EINTR) goto done;
        }
        if ((fds[0].revents && lt_exec_read(&rd[0][0], text, &used[0], limit)) ||
            (fds[1].revents && lt_exec_read(&rd[1][0], diagnostic, &used[1], limit))) goto done;
        if (fds[3].revents) {
            ssize_t n = send(in[1], input + sent, input_len - sent, MSG_NOSIGNAL);
            if (n > 0) {
                sent += (size_t)n;
                if (sent == input_len) lt_exec_close(&in[1]);
            } else if (n == 0 || errno == EPIPE || errno == ECONNRESET) lt_exec_close(&in[1]);
            else if (errno != EAGAIN && errno != EINTR) goto done;
        }
    }
    if (!group_killed) {
        (void)kill(pid, SIGKILL); // also covers timeout before setsid()
        (void)kill(-pid, SIGKILL);
        group_killed = true;
    }
    pid_t waited;
    do { waited = waitpid(pid, &code, 0); } while (waited < 0 && errno == EINTR);
    pid = -1;
    if (waited < 0) goto done;
    if (cm_local_stop()) goto stopped;

    *status = timed_out ? 124 : WIFEXITED(code) ? WEXITSTATUS(code) :
              WIFSIGNALED(code) ? 128 + WTERMSIG(code) : 125;
    text[used[0]] = diagnostic[used[1]] = '\0';
    *out = text;
    *errors = diagnostic;
    *err = NULL;
    rc = 0;
    goto done;

 stopped:
    *err = "subprocess cancelled";
 done:
    lt_exec_close(&in[0]);
    lt_exec_close(&in[1]);
    for (size_t i = 0; i < 3; ++i) {
        lt_exec_close(&rd[i][0]);
        lt_exec_close(&rd[i][1]);
    }
    if (pid > 0) {
        if (!group_killed) {
            (void)kill(pid, SIGKILL);
            (void)kill(-pid, SIGKILL);
        }
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    }
    if (rc) {
        free(text);
        free(diagnostic);
    }
    lt_exec_free_env(child_env);
    return rc;
}

int lt_exec(char *const argv[],const char *cwd,json_t *env,const char *input,
            int seconds,size_t limit,char **out,char **errors,int *status,const char **err) {
    return exec_checked(-1,argv,cwd,env,input,seconds,limit,out,errors,status,err);
}
int lt_exec_profile(int fd,char *const argv[],int seconds,size_t limit,
                    char **out,char **errors,int *status,const char **err) {
    return exec_checked(fd,argv,NULL,NULL,NULL,seconds,limit,out,errors,status,err);
}
