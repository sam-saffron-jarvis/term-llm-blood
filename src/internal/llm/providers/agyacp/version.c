#include "macos/compat.h"
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/llm/factory/provider.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { VERSION_LIMIT = 64 * 1024, VERSION_MS = 10000, VERSION_DRAIN_MS = 1000, VERSION_REAP_MS = 200 };

/* Go strings.Fields uses unicode.IsSpace, independently of the locale. */
static size_t version_space(const unsigned char *p, size_t n) {
    if (*p == ' ' || (*p >= '\t' && *p <= '\r'))
        return 1;
    if (n >= 2 && p[0] == 0xc2 && (p[1] == 0x85 || p[1] == 0xa0))
        return 2;
    if (n < 3)
        return 0;
    if ((p[0] == 0xe1 && p[1] == 0x9a && p[2] == 0x80) ||
        (p[0] == 0xe2 && p[1] == 0x80 &&
         ((p[2] >= 0x80 && p[2] <= 0x8a) || p[2] == 0xa8 || p[2] == 0xa9 || p[2] == 0xaf)) ||
        (p[0] == 0xe2 && p[1] == 0x81 && p[2] == 0x9f) ||
        (p[0] == 0xe3 && p[1] == 0x80 && p[2] == 0x80))
        return 3;
    return 0;
}

static bool version_bracket(unsigned char c) { return c && strchr("()[]{}<>,;", c) != NULL; }

static bool version_digit(unsigned char c) { return c >= '0' && c <= '9'; }

static bool version_alnum(unsigned char c) {
    return version_digit(c) || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

/* Match [0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*. */
static bool version_suffix(const unsigned char **p, const unsigned char *end) {
    for (;;) {
        if (*p == end || !version_alnum(**p))
            return false;
        do {
            ++*p;
        } while (*p < end && version_alnum(**p));
        if (*p == end || (**p != '.' && **p != '-'))
            return true;
        ++*p;
    }
}

/* Return 0 for a non-match, 1 for a matching but unsupported version, or 2
 * for a supported one. An overflowing but syntactically valid token still
 * counts towards ambiguity, just as it does before Go's strconv.Atoi. */
static int version_token(const unsigned char *p, const unsigned char *end) {
    while (p < end && version_bracket(*p))
        ++p;
    while (p < end && version_bracket(end[-1]))
        --end;
    if (p < end && *p == 'v')
        ++p;
    static const unsigned want[] = {1, 5, 12};
    int cmp = 0;
    bool overflow = false, prerelease = false;
    for (size_t i = 0; i < sizeof want / sizeof *want; ++i) {
        if (p == end || !version_digit(*p))
            return 0;
        unsigned long value = 0;
        do {
            unsigned digit = *p++ - '0';
            if (value > ((unsigned long)LONG_MAX - digit) / 10)
                overflow = true;
            else
                value = value * 10 + digit;
        } while (p < end && version_digit(*p));
        if (!cmp)
            cmp = value > want[i] ? 1 : value < want[i] ? -1 : 0;
        if (i < 2 && (p == end || *p++ != '.'))
            return 0;
    }
    if (p < end && *p == '-') {
        prerelease = true;
        ++p;
        if (!version_suffix(&p, end))
            return 0;
    }
    if (p < end && *p == '+') {
        ++p;
        if (!version_suffix(&p, end))
            return 0;
    }
    if (p != end)
        return 0;
    return !overflow && (cmp > 0 || (!cmp && !prerelease)) ? 2 : 1;
}

static bool version_supported(const unsigned char *p, size_t n) {
    const unsigned char *end = p + n;
    int match = 0;
    while (p < end) {
        size_t k = version_space(p, (size_t)(end - p));
        if (k) {
            p += k;
            continue;
        }
        const unsigned char *first = p++;
        while (p < end && !version_space(p, (size_t)(end - p)))
            ++p;
        int got = version_token(first, p);
        if (got) {
            if (match)
                return false;
            match = got;
        }
    }
    return match == 2;
}

static int version_raise(int fd) {
    if (fd < 0 || fd > STDERR_FILENO)
        return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    close(fd);
    return moved;
}

static int64_t version_now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) < 0)
        return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static _Noreturn void version_exec(pid_t owner, const char *binary, const char *cwd, char *const envp[],
                                   int output, int quiet) {
    if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0L, 0L, 0L) < 0 || getppid() != owner ||
        setpgid(0, 0) < 0 || prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) < 0 || chdir(cwd) < 0 ||
        dup2(quiet, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
        dup2(quiet, STDERR_FILENO) < 0 || close_range(3, UINT_MAX, 0) < 0)
        _exit(127);

    struct sigaction defaults = {.sa_handler = SIG_DFL};
    sigemptyset(&defaults.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig) {
        if (sig == SIGKILL || sig == SIGSTOP)
            continue;
        if (sigaction(sig, &defaults, NULL) < 0 && errno != EINVAL)
            _exit(127);
    }
    if (sigprocmask(SIG_SETMASK, &defaults.sa_mask, NULL) < 0)
        _exit(127);
    char *const argv[] = {(char *)binary, "--version", NULL};
    execve(binary, argv, envp);
    _exit(127);
}

/* Bound-route probe only. The caller supplies the already authorized absolute
 * path and exactly the cwd and environment used for ACP, with no fallback. */
int acp_version(const char *binary, const char *cwd, char *const envp[]) {
    struct sigaction child_action;
    if (!binary || binary[0] != '/' || !cwd || cwd[0] != '/' || !envp ||
        sigaction(SIGCHLD, NULL, &child_action) < 0 || child_action.sa_handler != SIG_DFL ||
        (child_action.sa_flags & SA_NOCLDWAIT))
        return 0;
    int64_t now = version_now();
    if (now < 0)
        return 0;
    int64_t deadline = now + VERSION_MS;
    int fds[2], ready = -1, status = 0, accepted = 0;
    if (pipe2(fds, O_CLOEXEC) < 0)
        return 0;
    unsigned char *out = malloc(VERSION_LIMIT + 1);
    fds[0] = version_raise(fds[0]);
    fds[1] = version_raise(fds[1]);
    int quiet = version_raise(open("/dev/null", O_RDWR | O_CLOEXEC));
    if (!out || fds[0] < 0 || fds[1] < 0 || quiet < 0 || fcntl(fds[0], F_SETFL, O_NONBLOCK) < 0)
        goto done;

    pid_t owner = getpid(), pid = fork();
    if (pid == 0)
        version_exec(owner, binary, cwd, envp, fds[1], quiet);
    if (pid < 0)
        goto done;
    (void)setpgid(pid, pid); /* The child also sets it before exec. */
    close(fds[1]);
    fds[1] = -1;
    close(quiet);
    quiet = -1;
    ready = (int)syscall(SYS_pidfd_open, pid, 0);
    if (ready < 0)
        goto stop;

    size_t used = 0;
    bool exited = false;
    while (fds[0] >= 0 || !exited) {
        now = version_now();
        if (now < 0 || now >= deadline)
            goto stop;
        struct pollfd watch[] = {{fds[0], POLLIN, 0}, {exited ? -1 : ready, POLLIN, 0}};
        int result = poll(watch, 2, (int)(deadline - now));
        if (result < 0 && errno == EINTR)
            continue;
        if (result <= 0 || ((watch[0].revents | watch[1].revents) & (POLLERR | POLLNVAL)))
            goto stop;
        if (watch[1].revents & POLLIN) {
            exited = true;
            now = version_now();
            if (now < 0)
                goto stop;
            if (deadline > now + VERSION_DRAIN_MS)
                deadline = now + VERSION_DRAIN_MS;
        }
        if (watch[0].revents & (POLLIN | POLLHUP)) {
            ssize_t n = read(fds[0], out + used, VERSION_LIMIT + 1 - used);
            if (n < 0 && (errno == EAGAIN || errno == EINTR))
                continue;
            if (n < 0)
                goto stop;
            if (!n) {
                close(fds[0]);
                fds[0] = -1;
            } else if ((used += (size_t)n) > VERSION_LIMIT)
                goto stop;
        }
    }
    accepted = version_supported(out, used);
stop:
    /* Kill the group while the leader is still unreaped so its PID/PGID cannot
     * be reused. Signal the leader too in case it never established the group. */
    (void)kill(-pid, SIGKILL);
    (void)kill(pid, SIGKILL);
    now = version_now();
    if (now >= 0) {
        deadline = now + VERSION_REAP_MS;
        pid_t reaped;
        while ((reaped = waitpid(pid, &status, WNOHANG)) == 0 || (reaped < 0 && errno == EINTR)) {
            now = version_now();
            if (now < 0 || now >= deadline)
                break;
            struct pollfd watch = {ready, POLLIN, 0};
            (void)poll(&watch, 1, ready >= 0 ? (int)(deadline - now) : 1);
        }
        accepted = accepted && reaped == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0;
    } else {
        (void)waitpid(pid, NULL, WNOHANG);
        accepted = 0;
    }
done:
    free(out);
    if (ready >= 0)
        close(ready);
    if (quiet >= 0)
        close(quiet);
    if (fds[0] >= 0)
        close(fds[0]);
    if (fds[1] >= 0)
        close(fds[1]);
    return accepted;
}
