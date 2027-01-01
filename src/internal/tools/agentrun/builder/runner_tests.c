#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/builder/runner_tests.h"
#include "internal/tools/agentrun/builder/sandbox.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/openat2.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define BUILD_COMMAND_PREFIX "python3 "
#define BUILD_COMMAND_MAX 256
#define BUILD_TEST_OUTPUT 2048
#define BUILD_TEST_MS 5000

enum build_child_report {
    BUILD_CHILD_SETUP = 1, BUILD_CHILD_SANDBOX, BUILD_CHILD_EXEC, BUILD_CHILD_READY,
};

static bool build_runner_alnum(unsigned char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9');
}

bool build_test_command_valid(const char *command)
{
    if (!command || strnlen(command, BUILD_COMMAND_MAX + 1) > BUILD_COMMAND_MAX ||
        strncmp(command, BUILD_COMMAND_PREFIX, sizeof BUILD_COMMAND_PREFIX - 1))
        return false;
    const char *p = command + sizeof BUILD_COMMAND_PREFIX - 1;
    do {
        /* Also excludes options, absolute paths, and all hidden components. */
        const char *component = p;
        if (!build_runner_alnum(*p) && *p != '_') return false;
        while (build_runner_alnum(*p) || *p == '_' || *p == '-' || *p == '.') ++p;
        if (!*p) return p - component > 3 && !memcmp(p - 3, ".py", 3);
    } while (*p++ == '/');
    return false;
}

static void build_test_close(int *fd)
{
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static bool build_test_nonblock(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

static bool build_test_limit(int name, rlim_t max)
{
    struct rlimit limit;
    if (getrlimit(name, &limit) < 0) return false;
    if (limit.rlim_cur < max) max = limit.rlim_cur;
    limit.rlim_cur = limit.rlim_max = max;
    return setrlimit(name, &limit) == 0;
}

static long long build_test_millis(void)
{
    struct timespec t;
    return clock_gettime(CLOCK_MONOTONIC, &t) == 0 ?
           t.tv_sec * 1000LL + t.tv_nsec / 1000000 : -1;
}

/* Invoked only in the forked child, with signals blocked. All inputs are
 * pre-duplicated above the destination range. The trusted bootstrap gets
 * the report pipe, but closes it before executing the test. Caller FDs
 * and provider credentials never reach either Python stage. */
static _Noreturn void build_test_child(pid_t parent, int root, int input, int output, int report,
                     const char *script)
{
    unsigned char reason = BUILD_CHILD_SETUP;
    if (dup3(report, 3, 0) < 0) goto fail;
    report = 3;
    if (prctl(PR_SET_PDEATHSIG, SIGKILL, 0L, 0L, 0L) < 0 || getppid() != parent ||
        fchdir(root) < 0 || dup3(root, 4, O_CLOEXEC) < 0 ||
        dup2(input, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
        dup2(output, STDERR_FILENO) < 0 || close_range(5, UINT_MAX, 0) < 0)
        goto fail;
    umask(077);
    struct sigaction sa = {.sa_handler = SIG_DFL};
    sigemptyset(&sa.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig) {
        if (sig != SIGKILL && sig != SIGSTOP && sigaction(sig, &sa, NULL) < 0 &&
            errno != EINVAL)
            goto fail;
    }
    if (sigprocmask(SIG_SETMASK, &sa.sa_mask, NULL) < 0 ||
        !build_test_limit(RLIMIT_CORE, 0) || !build_test_limit(RLIMIT_CPU, 3) ||
        !build_test_limit(RLIMIT_AS, 256u * 1024u * 1024u) ||
        !build_test_limit(RLIMIT_FSIZE, 0) || !build_test_limit(RLIMIT_NOFILE, 64))
        goto fail;
    reason = BUILD_CHILD_SANDBOX;
    if (build_sandbox_enter(4) != 0) goto fail;
    reason = BUILD_CHILD_EXEC;
    (void)build_sandbox_exec(script);
fail:
    (void)write(report, &reason, 1);
    _exit(127);
}

static bool build_test_capture(int *fd, char *dst, size_t *used, bool *truncated)
{
    char buf[4096];
    ssize_t n = read(*fd, buf, sizeof buf);
    if (n < 0) return errno == EAGAIN || errno == EINTR;
    if (n == 0) {
        build_test_close(fd);
        return true;
    }
    size_t left = BUILD_TEST_OUTPUT - *used;
    size_t copy = (size_t)n > left ? left : (size_t)n;
    if (copy < (size_t)n) *truncated = true;
    for (size_t i = 0; i < copy; ++i) {
        unsigned char c = buf[i];
        dst[(*used)++] = ((c < 0x20 && c != '\n' && c != '\t') || c == 0x7f) ? '?' : (char)c;
    }
    return true;
}

static json_t *build_test_result(const char *outcome, const char *diagnostic, char *out,
                         size_t used, bool truncated, int code, int signal_no)
{
    bool passed = !strcmp(outcome, "passed");
    const char *status = passed ? "ok" : !strcmp(outcome, "refused") ? "refused" : "error";
    json_t *output = json_stringn(out, used);
    if (!output) {
        /* Preserve valid UTF-8; sanitize binary data / partial final runes. */
        for (size_t i = 0; i < used; ++i)
            if ((unsigned char)out[i] >= 128) out[i] = '?';
        output = json_stringn(out, used);
    }
    if (!output) return NULL;
    char text[BUILD_TEST_OUTPUT + 192];
    snprintf(text, sizeof text, "%s%s%.*s%s", diagnostic[0] ? diagnostic : "Approved test passed.",
             used ? "\n" : "", (int)used, out, truncated ? "\n[test output truncated]" : "");
    json_t *result = json_pack("{s:s,s:s,s:s,s:s,s:O,s:b}", "status", status, "outcome", outcome,
                               "text", text, "error", diagnostic, "output", output,
                               "truncated", truncated);
    json_decref(output);
    if (!result) return NULL;
    if ((code >= 0 && json_object_set_new(result, "exit_code", json_integer(code)) < 0) ||
        (signal_no > 0 && json_object_set_new(result, "signal", json_integer(signal_no)) < 0)) {
        json_decref(result);
        return NULL;
    }
    return result;
}

json_t *build_test_run(int root_fd, const char *approved, const char *requested)
{
    char out[BUILD_TEST_OUTPUT + 1] = {0};
    bool truncated = false, timed_out = false;
    size_t used = 0;
    int status = 0, code = -1, signal_no = 0;
    int input[2] = {-1, -1}, capture[2] = {-1, -1}, report[2] = {-1, -1};
    int child_fds[4] = {-1, -1, -1, -1};
    pid_t pid = -1;
    unsigned char child_report = 0;
    bool reaped = false;
    const char *outcome = "refused", *diagnostic = "No matching approved builder test command.";
    if (!build_test_command_valid(approved) || !build_test_command_valid(requested) ||
        strcmp(approved, requested))
        goto finish;

    if (root_fd < 0) {
        outcome = "error";
        diagnostic = "Private builder test workspace is unavailable.";
        goto finish;
    }
    const char *script = approved + sizeof BUILD_COMMAND_PREFIX - 1;
    struct open_how how = {.flags = O_PATH | O_CLOEXEC,
                           .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV};
    int script_fd = (int)syscall(SYS_openat2, root_fd, script, &how, sizeof how);
    if (script_fd < 0) {
        if (errno == ENOSYS) diagnostic = "Secure builder test path resolution is unavailable.";
        else {
            outcome = "error";
            diagnostic = "Approved test script is unavailable in the private workspace.";
        }
        goto finish;
    }
    struct stat st;
    bool is_script = fstat(script_fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_nlink == 1;
    close(script_fd);
    if (!is_script) {
        diagnostic = "Approved test script must be a regular file without hard links.";
        goto finish;
    }

    struct sigaction sigchld;
    diagnostic = "Safe builder test process supervision is unavailable.";
    if (sigaction(SIGCHLD, NULL, &sigchld) < 0 || sigchld.sa_handler != SIG_DFL ||
        (sigchld.sa_flags & SA_NOCLDWAIT))
        goto finish;
    if (pipe2(input, O_CLOEXEC) < 0 || pipe2(capture, O_CLOEXEC) < 0 ||
        pipe2(report, O_CLOEXEC) < 0 || !build_test_nonblock(capture[0]) || !build_test_nonblock(report[0]))
        goto finish;
    build_test_close(&input[1]);
    const int source[] = {root_fd, input[0], capture[1], report[1]};
    for (size_t i = 0; i < sizeof source / sizeof *source; ++i) {
        child_fds[i] = fcntl(source[i], F_DUPFD_CLOEXEC, 5);
        if (child_fds[i] < 0) goto finish;
    }
    sigset_t all, old;
    sigfillset(&all);
    long long start = build_test_millis();
    if (start < 0 || pthread_sigmask(SIG_SETMASK, &all, &old) != 0) goto finish;
    pid_t parent = getpid();
    pid = fork();
    if (pid == 0) build_test_child(parent, child_fds[0], child_fds[1], child_fds[2], child_fds[3], script);
    (void)pthread_sigmask(SIG_SETMASK, &old, NULL);
    if (pid < 0) goto finish;

    build_test_close(&input[0]);
    build_test_close(&capture[1]);
    build_test_close(&report[1]);
    for (size_t i = 0; i < sizeof child_fds / sizeof *child_fds; ++i) build_test_close(&child_fds[i]);
    outcome = "error";
    diagnostic = "Could not supervise approved builder test.";
    while (!reaped || capture[0] >= 0 || report[0] >= 0) {
        long long now = build_test_millis();
        if (now < 0) goto finish;
        if (now - start >= BUILD_TEST_MS) {
            timed_out = !reaped;
            if (capture[0] >= 0) truncated = true;
            break;
        }
        struct pollfd fds[] = {{.fd = capture[0], .events = POLLIN},
                               {.fd = report[0], .events = POLLIN}};
        int left = (int)(BUILD_TEST_MS - (now - start));
        /* Even if the script closes output, keep supervising the child. */
        int ready = poll(fds, sizeof fds / sizeof *fds, left > 50 ? 50 : left);
        if (ready < 0 && errno != EINTR) goto finish;
        if (ready > 0 && fds[0].revents && !build_test_capture(&capture[0], out, &used, &truncated))
            goto finish;
        if (ready > 0 && fds[1].revents) {
            ssize_t n = read(report[0], &child_report, 1);
            if (n >= 0) build_test_close(&report[0]);
            else if (errno != EAGAIN && errno != EINTR) goto finish;
        }
        if (!reaped) {
            pid_t got = waitpid(pid, &status, WNOHANG);
            if (got == pid) reaped = true;
            else if (got < 0 && errno != EINTR) goto finish;
        }
    }
    if (child_report != BUILD_CHILD_READY) {
        outcome = "refused";
        diagnostic = child_report == BUILD_CHILD_EXEC ? "Could not start the isolated Python test runtime." :
                     "Required builder test isolation could not be established.";
    } else if (timed_out) {
        outcome = "timeout";
        diagnostic = "Approved builder test exceeded its 5-second wall-clock limit.";
    } else if (reaped && WIFEXITED(status)) {
        code = WEXITSTATUS(status);
        outcome = code == 0 ? "passed" : "failed";
        diagnostic = code == 0 ? "" : "Approved builder test returned a nonzero exit code.";
    } else if (reaped && WIFSIGNALED(status)) {
        outcome = "failed";
        signal_no = WTERMSIG(status);
        diagnostic = "Approved builder test terminated by a signal.";
    }
finish:
    if (pid > 0 && !reaped) {
        /* No subprocesses are admitted by the sandbox. Reap the only child;
         * WNOHANG first so we never signal a PID we no longer own. */
        pid_t got;
        do { got = waitpid(pid, &status, WNOHANG); } while (got < 0 && errno == EINTR);
        if (got == 0) {
            (void)kill(pid, SIGKILL);
            do { got = waitpid(pid, &status, 0); } while (got < 0 && errno == EINTR);
        }
    }
    build_test_close(&input[0]);
    build_test_close(&input[1]);
    build_test_close(&capture[0]);
    build_test_close(&capture[1]);
    build_test_close(&report[0]);
    build_test_close(&report[1]);
    for (size_t i = 0; i < sizeof child_fds / sizeof *child_fds; ++i) build_test_close(&child_fds[i]);
    /* Startup diagnostics belong to the trusted runtime, not the test.
     * In particular, never forward loader errors with host paths. */
    if (child_report != BUILD_CHILD_READY) {
        used = 0;
        truncated = false;
    }
    return build_test_result(outcome, diagnostic, out, used, truncated, code, signal_no);
}
