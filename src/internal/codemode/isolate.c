#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/codemode/code.h"

#include <errno.h>

#include <sys/resource.h>

#if defined(__linux__) || defined(__APPLE__)
/* Do not relax a tighter limit inherited from the host. */
static int cm_limit(int resource, rlim_t cap)
{
    struct rlimit limit;
    if (getrlimit(resource, &limit) != 0)
        return -1;
    if (limit.rlim_cur < cap)
        cap = limit.rlim_cur;
    limit.rlim_cur = cap;
    limit.rlim_max = cap;
    return setrlimit(resource, &limit);
}
#endif

#ifdef __linux__
#include <seccomp.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#define CM_LINUX_PACKET_FD 3
#define CM_LINUX_REPLY_FD 4
#define CM_LINUX_WORKER_MARKER "TERM_LLM_INTERNAL_CODE_WORKER"
#define CM_LINUX_CPU_SECONDS 2

static volatile sig_atomic_t cm_cpu_expired;

static void cm_linux_cpu_interrupt(int signo)
{
    (void)signo;
    cm_cpu_expired = 1;
}

bool cm_linux_cpu_expired(void)
{
    return cm_cpu_expired != 0;
}

static int cm_linux_arm_cpu_interrupt(void)
{
    // RLIMIT_CPU kills the process before a 2-second QuickJS deadline can
    // reliably report a stack. Budget CPU (not time waiting on tools) and
    // leave 100ms for QuickJS to unwind and send its failure packet. Install
    // the timer before seccomp; the handler only sets an in-process flag.
    struct sigaction action = {.sa_handler = cm_linux_cpu_interrupt};
    sigemptyset(&action.sa_mask);
    const struct itimerval timer = {
        .it_value = {.tv_sec = CM_LINUX_CPU_SECONDS - 1, .tv_usec = 900000},
    };
    if (sigaction(SIGPROF, &action, NULL) != 0)
        return -1;
    return setitimer(ITIMER_PROF, &timer, NULL);
}

int cm_isolate(int outfd)
{
    if (outfd < 0 ||
        prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) != 0 ||
        prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0 ||
        cm_limit(RLIMIT_CORE, 0) != 0 ||
        cm_limit(RLIMIT_CPU, CM_LINUX_CPU_SECONDS) != 0 ||
        /* AS includes inherited mappings, not just the 32 MiB JS heap. */
        cm_limit(RLIMIT_AS, 512UL * 1024 * 1024) != 0)
        return -1;

    /* Return EPERM for all unlisted syscalls, including libc fallbacks such
     * as timezone file lookups. Never permit the lookup itself. */
    scmp_filter_ctx filter = seccomp_init(SCMP_ACT_ERRNO(EPERM));
    if (!filter)
        return -1;

    int result = -1;
    static const int syscalls[] = {
        SCMP_SYS(brk), SCMP_SYS(munmap), SCMP_SYS(getrandom),
        SCMP_SYS(gettimeofday), SCMP_SYS(nanosleep),
        SCMP_SYS(exit), SCMP_SYS(exit_group), SCMP_SYS(rt_sigreturn),
    };
    for (size_t i = 0; i < sizeof(syscalls) / sizeof(syscalls[0]); i++) {
        if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, syscalls[i], 0) != 0)
            goto done;
    }

    /* QuickJS initializes static tables with pthread_once. Only the
     * private wake, never a shared futex or a blocking wait, is needed. */
    if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(futex), 1,
                         SCMP_A1(SCMP_CMP_EQ, FUTEX_WAKE_PRIVATE)) != 0)
        goto done;

    const uint64_t invalid_prot = ~(uint64_t)(PROT_READ | PROT_WRITE);
    if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(write), 1,
                         SCMP_A0(SCMP_CMP_EQ, (uint64_t)outfd)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mmap), 2,
                         SCMP_A2(SCMP_CMP_MASKED_EQ, invalid_prot, 0),
                         SCMP_A3(SCMP_CMP_EQ, MAP_PRIVATE | MAP_ANONYMOUS)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mprotect), 1,
                         SCMP_A2(SCMP_CMP_MASKED_EQ, invalid_prot, 0)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mremap), 1,
                         SCMP_A3(SCMP_CMP_MASKED_EQ, ~(uint64_t)MREMAP_MAYMOVE, 0)) != 0)
        goto done;

    /* glibc implements nanosleep via a relative CLOCK_REALTIME sleep. */
    static const int clocks[] = { CLOCK_MONOTONIC, CLOCK_REALTIME };
    for (size_t i = 0; i < sizeof(clocks) / sizeof(clocks[0]); i++) {
        if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(clock_gettime), 1,
                             SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i])) != 0 ||
            seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(clock_nanosleep), 2,
                             SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i]),
                             SCMP_A1(SCMP_CMP_EQ, 0)) != 0)
            goto done;
    }

    if (seccomp_load(filter) == 0)
        result = 0;
done:
    seccomp_release(filter);
    return result;
}

static bool cm_linux_frame(const char *bytes, ssize_t len, size_t capacity)
{
    return len > 0 && (size_t)len <= capacity && bytes[len - 1] == '\0' &&
           memchr(bytes, '\0', (size_t)len - 1) == NULL;
}

// A fresh image carries no CLI heap, provider credentials, or other cells.
// Copy bounded bootstrap packets before filtering syscalls, but do not parse
// them until the same deny-by-default sandbox used by local cells is active.
__attribute__((constructor)) static void cm_linux_worker(void)
{
    const char *mode = getenv(CM_LINUX_WORKER_MARKER);
    if (!mode)
        return;
    bool bridged = !strcmp(mode, "bridge");
    if ((!bridged && strcmp(mode, "local")) || clearenv())
        _exit(1);
    close(0); close(1); close(2);
    if (close_range(CM_LINUX_REPLY_FD + 1, ~0u, 0))
        _exit(1);
    if (signal(SIGALRM, SIG_DFL) == SIG_ERR)
        _exit(1);
    alarm(bridged ? 180 : 3);
    const struct cm_reply *reply = NULL;
    if (fcntl(CM_LINUX_REPLY_FD, F_GETFD) >= 0) {
        reply = cm_reply_map(CM_LINUX_REPLY_FD);
        if (!reply || close(CM_LINUX_REPLY_FD))
            _exit(1);
    } else if (errno != EBADF) {
        _exit(1);
    }
    char code[CM_MAX_CODE + 1], snapshot[CM_MAX_STATE + 1], roster[CM_MAX_STATE + 1];
    int fd = CM_LINUX_PACKET_FD;
    ssize_t a = recv(fd, code, sizeof code, MSG_TRUNC | MSG_DONTWAIT);
    ssize_t b = recv(fd, snapshot, sizeof snapshot, MSG_TRUNC | MSG_DONTWAIT);
    ssize_t c = recv(fd, roster, sizeof roster, MSG_TRUNC | MSG_DONTWAIT);
    if ((bridged && cm_linux_arm_cpu_interrupt() != 0) || cm_isolate(fd) ||
        !cm_linux_frame(code, a, sizeof code) || !cm_linux_frame(snapshot, b, sizeof snapshot) ||
        !cm_linux_frame(roster, c, sizeof roster))
        _exit(1);
    char *packet = cm_eval(code, snapshot, 2000, c > 1 ? roster : NULL, reply, bridged);
    if (!packet)
        _exit(1);
    size_t len = strnlen(packet, CM_MAX_PACKET + 1);
    _exit(len <= CM_MAX_PACKET && write(fd, packet, len) == (ssize_t)len ? 0 : 1);
}

static int cm_linux_send_bootstrap(int fd, const char *data)
{
    size_t len = strlen(data) + 1;
    return send(fd, data, len, MSG_DONTWAIT | MSG_NOSIGNAL) == (ssize_t)len ? 0 : -1;
}

int cm_linux_start(pid_t *pid, int *fd, const char *code, const char *snapshot,
                   const char *roster, int reply_fd, bool bridged)
{
    static char exe[] = "/proc/self/exe"; // the active image, not searched via PATH
    char *argv[] = {exe, NULL};
    char *env[] = {bridged ? CM_LINUX_WORKER_MARKER "=bridge" : CM_LINUX_WORKER_MARKER "=local", NULL};
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair))
        return -1;
    // The child must not block or read partially supplied bootstrap data.
    int room = 4 * CM_MAX_PACKET;
    if (setsockopt(pair[0], SOL_SOCKET, SO_SNDBUF, &room, sizeof room) ||
        cm_linux_send_bootstrap(pair[0], code) || cm_linux_send_bootstrap(pair[0], snapshot) ||
        cm_linux_send_bootstrap(pair[0], roster ? roster : "")) {
        close(pair[1]); close(pair[0]);
        return -1;
    }
    pid_t owner = getpid();
    sigset_t empty;
    sigemptyset(&empty);
    *pid = fork();
    if (*pid == 0) {
        // Death notification survives this unprivileged exec. Check the
        // parent once installed to cover a death immediately after fork.
        if (prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) ||
            prctl(PR_SET_PDEATHSIG, SIGKILL, 0L, 0L, 0L) || getppid() != owner)
            _exit(1);
        if (pair[1] == CM_LINUX_PACKET_FD ? fcntl(pair[1], F_SETFD, 0) < 0
                                       : dup2(pair[1], CM_LINUX_PACKET_FD) < 0)
            _exit(1);
        if (reply_fd >= 0 ? dup2(reply_fd, CM_LINUX_REPLY_FD) < 0 :
                            (close(CM_LINUX_REPLY_FD) < 0 && errno != EBADF))
            _exit(1);
        if (close_range(CM_LINUX_REPLY_FD + 1, ~0u, 0) ||
            sigprocmask(SIG_SETMASK, &empty, NULL))
            _exit(1);
        close(0); close(1); close(2);
        execve(exe, argv, env);
        _exit(1);
    }
    close(pair[1]);
    if (*pid < 0) {
        close(pair[0]);
        return -1;
    }
    *fd = pair[0];
    return 0;
}
#elif defined(__APPLE__)
#include "internal/codemode/darwin_worker.h"

#include <mach/mach.h>
#include <poll.h>
#include <sandbox.h>
#include <spawn.h>
#include <sys/uio.h>

// The only authority carried into the fresh image is descriptor 3. Do not
// grant file, socket creation/connect, Mach service, exec, fork or signal
// operations. An already-connected unix stream needs no network rule.
int cm_isolate(int outfd)
{
    // Darwin rejects a small RLIMIT_AS for its shared-cache mappings. The
    // clean worker has a bounded QuickJS heap, stack and fixed wire buffers.
    if (outfd != CM_WORKER_FD || cm_limit(RLIMIT_CORE, 0) != 0 ||
        cm_limit(RLIMIT_CPU, 2) != 0)
        return -1;

    mach_port_t bootstrap = MACH_PORT_NULL;
    if (task_get_special_port(mach_task_self(), TASK_BOOTSTRAP_PORT, &bootstrap) != KERN_SUCCESS ||
        task_set_special_port(mach_task_self(), TASK_BOOTSTRAP_PORT, MACH_PORT_NULL) != KERN_SUCCESS ||
        (MACH_PORT_VALID(bootstrap) && mach_port_deallocate(mach_task_self(), bootstrap) != KERN_SUCCESS))
        return -1;

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    char *error = NULL;
    int result = sandbox_init("(version 1)(deny default (with no-log))", 0, &error);
    if (error) sandbox_free_error(error);
    return result;
#pragma clang diagnostic pop
}

// SOCK_SEQPACKET is not provided for AF_UNIX on Darwin. Use a private
// framed stream instead. The parent never blocks consuming a guest frame.
static int cm_read_all(int fd, void *data, size_t size, int flags)
{
    char *dst = data;
    while (size) {
        ssize_t n = recv(fd, dst, size, flags);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        dst += n;
        size -= (size_t)n;
    }
    return 0;
}

ssize_t cm_darwin_peek(int fd, char *tag)
{
    uint32_t size;
    char data[CM_MAX_PACKET];
    struct iovec iov[] = {{&size, sizeof size}, {data, sizeof data}};
    struct msghdr msg = {.msg_iov = iov, .msg_iovlen = 2};
    ssize_t n = recvmsg(fd, &msg, MSG_PEEK | MSG_DONTWAIT);
    if (n <= 0)
        return n;
    if ((size_t)n >= sizeof size) {
        if (!size || size > sizeof data) {
            errno = EPROTO;
            return -1;
        }
        if ((size_t)n >= sizeof size + size) {
            *tag = data[0];
            return size;
        }
    }
    // An incomplete frame followed by EOF must not race a later callback.
    struct pollfd ready = {fd, POLLIN, 0};
    if (poll(&ready, 1, 0) > 0 && (ready.revents & (POLLERR | POLLHUP))) {
        errno = EPROTO;
        return -1;
    }
    errno = EAGAIN;
    return -1;
}

static ssize_t cm_take(int fd, char *data, size_t capacity, int flags)
{
    uint32_t size;
    if (cm_read_all(fd, &size, sizeof size, flags) != 0 || !size || size > capacity ||
        cm_read_all(fd, data, size, flags) != 0)
        return -1;
    return size;
}

ssize_t cm_darwin_take(int fd, char *data, size_t capacity)
{
    // Only called after peek guarantees there are enough queued bytes.
    return cm_take(fd, data, capacity, MSG_DONTWAIT);
}

int cm_darwin_send(int fd, const char *data, size_t size, bool nonblock)
{
    if (!size || size > CM_MAX_PACKET)
        return -1;
    uint32_t count = (uint32_t)size;
    struct iovec iov[] = {{&count, sizeof count}, {(void *)data, size}};
    struct msghdr msg = {.msg_iov = iov, .msg_iovlen = 2};
    // A short write invalidates the stream. Never replay it or wait in the host.
    return sendmsg(fd, &msg, nonblock ? MSG_DONTWAIT : 0) == (ssize_t)(sizeof count + size) ? 0 : -1;
}

bool cm_darwin_worker_closed(int wait_ms)
{
    // Readability may be a pending tool reply; only connection failure
    // interrupts JS and timers. The evaluator validates the reply frame.
    struct pollfd ready = {CM_WORKER_FD, POLLIN, 0};
    int rc = poll(&ready, 1, wait_ms);
    return (rc > 0 && (ready.revents & (POLLHUP | POLLERR | POLLNVAL))) ||
           (rc < 0 && errno != EINTR);
}

ssize_t cm_darwin_reply(char *data, size_t capacity, const struct timespec *deadline)
{
    struct pollfd ready = {CM_WORKER_FD, POLLIN, 0};
    for (;;) {
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
            return -1;
        int64_t ns = (deadline->tv_sec - now.tv_sec) * INT64_C(1000000000) + deadline->tv_nsec - now.tv_nsec;
        if (ns <= 0)
            return -1;
        int polled = poll(&ready, 1, (int)((ns + 999999) / 1000000));
        if (polled > 0)
            return cm_take(CM_WORKER_FD, data, capacity, 0);
        if (polled == 0 || errno != EINTR)
            return -1;
    }
}

#define CM_WORKER_MARKER "TERM_LLM_INTERNAL_CODE_WORKER"

// Run before CLI initialization, with no configuration or provider secrets in
// this address space. Never parse bootstrap data until the sandbox is active.
__attribute__((constructor)) static void cm_darwin_worker(void)
{
    const char *mode = getenv(CM_WORKER_MARKER);
    if (!mode)
        return;
    bool bridged = !strcmp(mode, "bridge");
    if ((!bridged && strcmp(mode, "local")) || clearenv())
        _exit(1);
    close(0); close(1); close(2);
    alarm(bridged ? CM_WORKER_BRIDGE_SECONDS : 3);
    if (close_range(CM_WORKER_FD + 1, ~0u, 0) || cm_isolate(CM_WORKER_FD)) {
        static const char packet[] = "{\"ok\":false,\"output\":\"\",\"writes\":{},\"error\":\"Cannot install Code Mode worker sandbox\"}";
        (void)cm_darwin_send(CM_WORKER_FD, packet, sizeof packet - 1, false);
        _exit(1);
    }

    char code[CM_MAX_CODE + 1], snapshot[CM_MAX_STATE + 1], roster[CM_MAX_STATE + 1];
    ssize_t a = cm_take(CM_WORKER_FD, code, sizeof code, 0);
    ssize_t b = cm_take(CM_WORKER_FD, snapshot, sizeof snapshot, 0);
    ssize_t c = cm_take(CM_WORKER_FD, roster, sizeof roster, 0);
    if (a < 1 || b < 1 || c < 1 || memchr(code, 0, (size_t)a - 1) ||
        memchr(snapshot, 0, (size_t)b - 1) || memchr(roster, 0, (size_t)c - 1) ||
        code[a - 1] || snapshot[b - 1] || roster[c - 1])
        _exit(1);
    char *packet = cm_eval(code, snapshot, CM_WORKER_EVAL_MS, c > 1 ? roster : NULL, NULL, bridged);
    if (!packet || cm_darwin_send(CM_WORKER_FD, packet, strlen(packet), false) != 0)
        _exit(1);
    _exit(0);
}

int cm_darwin_start(pid_t *pid, int *fd, const char *code, const char *snapshot,
                    const char *roster, bool bridged)
{
    const char *exe = term_mac_executable();
    int pair[2];
    if (!*exe || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair) != 0)
        return -1;
    int rc = -1;
    int room = 4 * CM_MAX_PACKET, one = 1;
    for (unsigned i = 0; i < 2; ++i) {
        if (setsockopt(pair[i], SOL_SOCKET, SO_SNDBUF, &room, sizeof room) != 0 ||
            setsockopt(pair[i], SOL_SOCKET, SO_RCVBUF, &room, sizeof room) != 0 ||
            setsockopt(pair[i], SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one) != 0)
            goto done;
    }
    // Queue bootstrap frames before spawn so the host cannot be blocked by
    // the sandbox startup. Only code, frozen state and the granted roster cross.
    if (!roster)
        roster = "";
    if (cm_darwin_send(pair[0], code, strlen(code) + 1, true) ||
        cm_darwin_send(pair[0], snapshot, strlen(snapshot) + 1, true) ||
        cm_darwin_send(pair[0], roster, strlen(roster) + 1, true))
        goto done;

    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attr;
    if (posix_spawn_file_actions_init(&actions) != 0)
        goto done;
    if (posix_spawnattr_init(&attr) == 0) {
        sigset_t empty, defaults;
        sigemptyset(&empty);
        sigfillset(&defaults);
        char *argv[] = {(char *)exe, NULL};
        char *env[] = {bridged ? CM_WORKER_MARKER "=bridge" : CM_WORKER_MARKER "=local", NULL};
        int setup = pair[1] == CM_WORKER_FD
            ? posix_spawn_file_actions_addinherit_np(&actions, CM_WORKER_FD)
            : posix_spawn_file_actions_adddup2(&actions, pair[1], CM_WORKER_FD);
        if (!setup && !posix_spawnattr_setsigmask(&attr, &empty) &&
            !posix_spawnattr_setsigdefault(&attr, &defaults) &&
            !posix_spawnattr_setflags(&attr, POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSID |
                                     POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF) &&
            posix_spawn(pid, exe, &actions, &attr, argv, env) == 0) {
            *fd = pair[0];
            rc = 0;
        }
        posix_spawnattr_destroy(&attr);
    }
    posix_spawn_file_actions_destroy(&actions);
 done:
    close(pair[1]);
    if (rc != 0)
        close(pair[0]);
    return rc;
}
#else
/* There is no equivalent sandbox on this platform: never run the cell. */
int cm_isolate(int outfd)
{
    (void)outfd;
    errno = ENOTSUP;
    return -1;
}
#endif
