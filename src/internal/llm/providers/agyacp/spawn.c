#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/llm/factory/provider.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { REPORT_FD = 4, FIRST_TEMP_FD = 5, START_MS = 2000, TERM_MS = 50, REAP_MS = 250 };

/* Also the number named in CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR. */
enum { CLI_EXTRA_FD = 3 };

static int64_t monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) < 0)
        return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int remaining_ms(int64_t deadline) {
    int64_t now = monotonic_ms();
    return now < 0 || now >= deadline ? 0 : (int)(deadline - now);
}

static int raise_fd(int fd) {
    if (fd < 0 || fd >= FIRST_TEMP_FD)
        return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, FIRST_TEMP_FD);
    close(fd);
    return moved;
}

static bool open_pipe(int fds[2]) {
    if (pipe2(fds, O_CLOEXEC) < 0)
        return false;
    fds[0] = raise_fd(fds[0]);
    fds[1] = raise_fd(fds[1]);
    return fds[0] >= 0 && fds[1] >= 0;
}

static void close_pipe(int fds[2]) {
    if (fds[0] >= 0)
        close(fds[0]);
    if (fds[1] >= 0)
        close(fds[1]);
}

void acp_reap(pid_t pid) {
    /* Only signal while the caller still owns the unreaped leader. Retain its
     * PID through SIGKILL even if TERM already stopped it. */
    siginfo_t info;
    if (pid <= 0 || waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0)
        return;
    if (kill(-pid, SIGTERM) < 0)
        (void)kill(pid, SIGTERM); /* setpgid may not have run. */
    int64_t start = monotonic_ms();
    if (start >= 0) {
        int left;
        while ((left = remaining_ms(start + TERM_MS)) > 0)
            (void)poll(NULL, 0, left);
    }
    (void)kill(-pid, SIGKILL);
    (void)kill(pid, SIGKILL);

    /* A task stuck in uninterruptible kernel I/O cannot be reaped until it
     * exits. Do not block the caller indefinitely in that case. */
    start = monotonic_ms();
    for (;;) {
        pid_t result = waitpid(pid, NULL, WNOHANG);
        if (result == pid || (result < 0 && errno != EINTR))
            break;
        int left = start < 0 ? 0 : remaining_ms(start + REAP_MS);
        if (left == 0)
            break;
        (void)poll(NULL, 0, left < 5 ? left : 5);
    }
}

static _Noreturn void exec_acp(pid_t owner, const char *cwd, char *const argv[], char *const envp[],
                               int in, int out, int err, int extra, int report) {
    if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0L, 0L, 0L) < 0 || getppid() != owner ||
        setpgid(0, 0) < 0 || prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) < 0 || chdir(cwd) < 0 ||
        dup2(in, STDIN_FILENO) < 0 || dup2(out, STDOUT_FILENO) < 0 || dup2(err, STDERR_FILENO) < 0 ||
        (extra >= 0 ? dup2(extra, CLI_EXTRA_FD) < 0 : close(CLI_EXTRA_FD) < 0 && errno != EBADF) ||
        dup3(report, REPORT_FD, O_CLOEXEC) < 0)
        goto fail;
    report = REPORT_FD;
    if (close_range(FIRST_TEMP_FD, UINT_MAX, 0) < 0)
        goto fail;

    struct sigaction defaults = {.sa_handler = SIG_DFL};
    sigemptyset(&defaults.sa_mask);
    for (int sig = 1; sig < NSIG; sig++) {
        if (sig != SIGKILL && sig != SIGSTOP && sigaction(sig, &defaults, NULL) < 0 && errno != EINVAL)
            goto fail;
    }
    if (sigprocmask(SIG_SETMASK, &defaults.sa_mask, NULL) < 0)
        goto fail;
    execve(argv[0], argv, envp);
fail:
    /* A byte denotes setup failure; successful exec closes the report pipe. */
    (void)write(report, "!", 1);
    _exit(127);
}

static bool started(int fd) {
    int64_t start = monotonic_ms();
    if (start < 0)
        return false;
    struct pollfd ready = {.fd = fd, .events = POLLIN};
    int left;
    while ((left = remaining_ms(start + START_MS)) > 0) {
        int result = poll(&ready, 1, left);
        if (result < 0 && errno == EINTR)
            continue;
        if (result <= 0 || !(ready.revents & (POLLIN | POLLHUP)))
            break;
        char byte;
        ssize_t n = read(fd, &byte, 1);
        if (n < 0 && errno == EINTR)
            continue;
        return n == 0;
    }
    return false;
}

/* On success the caller owns the pipe ends and the sole right to reap pid.
 * Without errors, stderr is discarded. The child reads extra, if any, as
 * CLI_EXTRA_FD; no other descriptor is inherited. */
int cli_spawn(const char *cwd, char *const argv[], char *const envp[], int extra, pid_t *pid, int *input,
              int *output, int *errors) {
    *pid = 0;
    *input = *output = -1;
    if (errors)
        *errors = -1;
    struct sigaction child_action;
    if (!argv[0] || argv[0][0] != '/' || sigaction(SIGCHLD, NULL, &child_action) < 0 ||
        child_action.sa_handler != SIG_DFL || (child_action.sa_flags & SA_NOCLDWAIT))
        return 0;

    int in[2] = {-1, -1}, out[2] = {-1, -1}, err[2] = {-1, -1}, ready[2] = {-1, -1};
    if (!open_pipe(in) || !open_pipe(out) || !open_pipe(ready) ||
        fcntl(in[1], F_SETFL, O_NONBLOCK) < 0 || fcntl(out[0], F_SETFL, O_NONBLOCK) < 0)
        goto done;
    if (errors) {
        if (!open_pipe(err) || fcntl(err[0], F_SETFL, O_NONBLOCK) < 0)
            goto done;
    } else if ((err[1] = raise_fd(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW))) < 0)
        goto done;

    sigset_t all, previous;
    if (sigfillset(&all) < 0 || pthread_sigmask(SIG_BLOCK, &all, &previous) != 0)
        goto done;
    pid_t owner = getpid();
    pid_t child = fork();
    if (!child)
        exec_acp(owner, cwd, argv, envp, in[0], out[1], err[1], extra, ready[1]);
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (child < 0)
        goto done;

    close(ready[1]);
    ready[1] = -1;
    if (!started(ready[0])) {
        acp_reap(child);
        goto done;
    }
    *pid = child;
    *input = in[1];
    *output = out[0];
    in[1] = out[0] = -1;
    if (errors) {
        *errors = err[0];
        err[0] = -1;
    }
done:
    close_pipe(in);
    close_pipe(out);
    close_pipe(err);
    close_pipe(ready);
    return *pid != 0;
}

int acp_spawn(const char *binary, const char *cwd, const char *profile, const char *app,
              char *const envp[], pid_t *pid, int *input, int *output) {
    if (!pid || !input || !output || input == output)
        return 0;
    *pid = 0;
    *input = *output = -1;
    if (!binary || !cwd || !*cwd || !profile || !*profile || !app || !*app || !envp)
        return 0;
    char *const argv[] = {(char *)binary,   "acp",          "--agent",
                          "term-llm",       "--gemini-dir", (char *)profile,
                          "--app-data-dir", (char *)app,    NULL};
    return cli_spawn(cwd, argv, envp, -1, pid, input, output, NULL);
}
