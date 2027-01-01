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
#include <strings.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define SDK_NAME "term-llm-provider-sdk"
#define SDK_PACKET_LIMIT (36u * 1024u * 1024u)

enum { SDK_PENDING = 3, SDK_KEY = 4, SDK_OK = 200, SDK_TIMEOUT = 1, SDK_FAIL = 0 };

/* Like the native HTTP transport, the caller serializes one invocation. */
static struct {
    pid_t pid;
    int output;
    char *data;
    size_t length;
    uint64_t deadline;
    unsigned status;
    bool keyboard_closed;
} sdk = {.output = -1};

static bool sdk_now(uint64_t *ms) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) < 0) return false;
    *ms = (uint64_t)ts.tv_sec * 1000 + (uint64_t)ts.tv_nsec / 1000000;
    return true;
}

static int sdk_raise(int fd) {
    if (fd < 0 || fd > STDERR_FILENO) return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    close(fd);
    return moved;
}

static int sdk_executable(void) {
    char path[PATH_MAX];
#ifdef __APPLE__
    ssize_t n = snprintf(path, sizeof path, "%s", term_mac_executable());
#else
    ssize_t n = readlink("/proc/self/exe", path, sizeof path - 1);
#endif
    if (n <= 0 || (size_t)n >= sizeof path - 1 || path[0] != '/') return -1;
    path[n] = '\0';
    static const char deleted[] = " (deleted)";
    if ((size_t)n >= sizeof deleted - 1 && !strcmp(path + n - (sizeof deleted - 1), deleted))
        return -1;
    char *base = strrchr(path, '/') + 1;
    if (sizeof path - (size_t)(base - path) < sizeof SDK_NAME) return -1;
    memcpy(base, SDK_NAME, sizeof SDK_NAME);

    /* Pin the regular sibling; don't follow a leaf symlink or run a script.
     * Linux execveat on this CLOEXEC fd intentionally cannot open a shebang. */
    int fd = sdk_raise(open(path, O_PATH | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW));
    struct stat st;
    if (fd >= 0 && (fstat(fd, &st) < 0 || !S_ISREG(st.st_mode))) {
        close(fd);
        return -1;
    }
    return fd;
}

static int sdk_packet(const char *packet, size_t length) {
    int fd = sdk_raise(memfd_create(SDK_NAME, MFD_CLOEXEC | MFD_ALLOW_SEALING));
    if (fd < 0) return -1;
    while (length) {
        ssize_t n = write(fd, packet, length);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) goto fail;
        packet += n;
        length -= (size_t)n;
    }
    if (lseek(fd, 0, SEEK_SET) == 0 &&
        fcntl(fd, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_WRITE | F_SEAL_SHRINK | F_SEAL_GROW) == 0)
        return fd;
fail:
    close(fd);
    return -1;
}

static char **sdk_env(void) {
    /* Keep HOME and provider credential variables, but not ambient proxies. */
    size_t count = 0, kept = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 1, sizeof *env);
    if (!env) return NULL;
    for (size_t i = 0; i < count; i++) {
        char *value = environ[i];
        if (!strncasecmp(value, "HTTP_PROXY=", 11) || !strncasecmp(value, "HTTPS_PROXY=", 12) ||
            !strncasecmp(value, "ALL_PROXY=", 10) || !strncasecmp(value, "NO_PROXY=", 9))
            continue;
        env[kept++] = value;
    }
    return env;
}

static void sdk_exec(pid_t owner, int exe, int input, int output, int quiet, char **env) {
    if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0L, 0L, 0L) < 0 || getppid() != owner ||
        setpgid(0, 0) < 0 || prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) < 0 ||
        dup2(input, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
        dup2(quiet, STDERR_FILENO) < 0 || (exe != 3 && dup3(exe, 3, O_CLOEXEC) < 0) ||
        close_range(4, UINT_MAX, 0) < 0)
        _exit(127);

    struct sigaction defaults = {.sa_handler = SIG_DFL};
    sigemptyset(&defaults.sa_mask);
    for (int sig = 1; sig < NSIG; sig++) {
        if (sig == SIGKILL || sig == SIGSTOP) continue;
        if (sigaction(sig, &defaults, NULL) < 0 && errno != EINVAL) _exit(127);
    }
    if (sigprocmask(SIG_SETMASK, &defaults.sa_mask, NULL) < 0) _exit(127);
    char *const argv[] = {SDK_NAME, NULL};
    execveat(3, "", argv, env, AT_EMPTY_PATH);
    _exit(127);
}

static void sdk_close_output(void) {
    if (sdk.output >= 0) close(sdk.output);
    sdk.output = -1;
}

static bool sdk_reap(void) {
    if (sdk.pid <= 0) return true;
    pid_t result = waitpid(sdk.pid, NULL, WNOHANG);
    if (result == sdk.pid || (result < 0 && errno == ECHILD)) sdk.pid = 0;
    return sdk.pid == 0;
}

static void sdk_signal(int signal) {
    (void)kill(-sdk.pid, signal);
    /* The leader may not have created its group yet. */
    (void)kill(sdk.pid, signal);
}

static void sdk_terminate(void) {
    sdk_close_output();
    if (sdk.pid <= 0) return;

    /* Keep even an exited leader unreaped until group signaling is complete,
     * so the PID cannot be reused between TERM and KILL. */
    uint64_t start, now;
    sdk_signal(SIGTERM);
    if (sdk_now(&start)) {
        while (sdk_now(&now) && now - start < 50)
            (void)poll(NULL, 0, (int)(50 - (now - start)));
    }
    sdk_signal(SIGKILL);
    if (sdk_now(&start)) {
        while (!sdk_reap() && sdk_now(&now) && now - start < 200)
            (void)poll(NULL, 0, 5);
    }
    /* An uninterruptible child may outlive the bound. Keep its PID for a
     * later stop/begin rather than waiting forever or replacing the slot. */
    (void)sdk_reap();
}

void provider_sdk_stop(void) {
    sdk_terminate();
    if (sdk.data) explicit_bzero(sdk.data, sdk.length);
    free(sdk.data);
    sdk.data = NULL;
    sdk.length = 0;
    sdk.status = SDK_FAIL;
}

/* Launch returns 0/-1; the poll status codes belong to provider_sdk_step. */
int provider_sdk_begin(const char *packet, uint64_t ms) {
    struct sigaction child;
    if (sdk.data || !sdk_reap() || !packet || !ms || getuid() != geteuid() ||
        getgid() != getegid() || sigaction(SIGCHLD, NULL, &child) < 0 ||
        child.sa_handler != SIG_DFL || (child.sa_flags & SA_NOCLDWAIT))
        return -1;
    size_t length = strnlen(packet, SDK_PACKET_LIMIT + 1);
    if (!length || length > SDK_PACKET_LIMIT) return -1;

    int exe = -1, input = -1, quiet = -1, fds[2] = {-1, -1};
    char **env = NULL;
    char *data = NULL;
    int result = -1;
    if ((exe = sdk_executable()) < 0 || (input = sdk_packet(packet, length)) < 0 ||
        (quiet = sdk_raise(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW))) < 0 ||
        pipe2(fds, O_CLOEXEC) < 0)
        goto done;
    fds[0] = sdk_raise(fds[0]);
    fds[1] = sdk_raise(fds[1]);
    if (fds[0] < 0 || fds[1] < 0 || fcntl(fds[0], F_SETFL, O_NONBLOCK) < 0 ||
        !(env = sdk_env()) || !(data = malloc(GPT_LIMIT + 1)))
        goto done;

    uint64_t now;
    sigset_t all, previous;
    pid_t owner = getpid();
    if (!sdk_now(&now) || sigfillset(&all) < 0 || pthread_sigmask(SIG_BLOCK, &all, &previous) != 0)
        goto done;
    pid_t pid = fork();
    if (pid == 0) sdk_exec(owner, exe, input, fds[1], quiet, env);
    if (pid > 0) (void)setpgid(pid, pid); /* Also establish the group from the parent. */
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (pid < 0) goto done;

    data[0] = '\0';
    sdk.pid = pid;
    sdk.output = fds[0];
    sdk.data = data;
    sdk.length = 0;
    sdk.deadline = ms > UINT64_MAX - now ? UINT64_MAX : now + ms;
    sdk.keyboard_closed = false;
    sdk.status = SDK_PENDING;
    fds[0] = -1;
    data = NULL;
    result = 0;
done:
    if (exe >= 0) close(exe);
    if (input >= 0) close(input);
    if (quiet >= 0) close(quiet);
    if (fds[0] >= 0) close(fds[0]);
    if (fds[1] >= 0) close(fds[1]);
    free(env);
    free(data);
    return result;
}

static void sdk_check_exit(void) {
    if (sdk.output >= 0) return;
    siginfo_t info = {0};
    if (waitid(P_PID, (id_t)sdk.pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0) {
        if (errno == EINTR) return;
        if (errno == ECHILD) sdk.pid = 0;
        sdk.status = SDK_FAIL;
        sdk_terminate();
    } else if (info.si_pid) {
        /* Don't leave group members running after a normal leader exit. */
        sdk_signal(SIGKILL);
        (void)sdk_reap();
        sdk.status = info.si_code == CLD_EXITED && info.si_status == 0 ? SDK_OK : SDK_FAIL;
    }
}

static bool sdk_read_output(void) {
    /* Limit work per poll even if the child is producing bytes continuously. */
    const size_t budget = 256u * 1024u;
    size_t room = GPT_LIMIT - sdk.length;
    char extra;
    char *dest = room ? sdk.data + sdk.length : &extra;
    ssize_t n = read(sdk.output, dest, room ? (room < budget ? room : budget) : 1);
    if (n == 0) sdk_close_output();
    if (n <= 0) return n == 0 || errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR;
    if (!room) return false;
    if (memchr(dest, '\0', (size_t)n)) {
        explicit_bzero(dest, (size_t)n);
        return false;
    }
    sdk.length += (size_t)n;
    sdk.data[sdk.length] = '\0';
    return true;
}

unsigned provider_sdk_step(int keyboard, const char **data, size_t *length) {
    bool key = false;
    if (sdk.status == SDK_PENDING) {
        sdk_check_exit();
        if (sdk.status != SDK_PENDING) goto done;
        uint64_t now;
        if (!sdk_now(&now)) goto fail;
        if (now >= sdk.deadline) goto timeout;
        uint64_t left = sdk.deadline - now;
        struct pollfd fds[] = {
            {.fd = sdk.output, .events = POLLIN},
            {.fd = keyboard && !sdk.keyboard_closed ? STDIN_FILENO : -1, .events = POLLIN},
        };
        int ready = poll(fds, 2, left < 50 ? (int)left : 50);
        if (ready < 0 && errno != EINTR) goto fail;
        if (ready > 0) {
            if ((fds[0].revents & (POLLERR | POLLNVAL)) ||
                ((fds[0].revents & (POLLIN | POLLHUP)) && !sdk_read_output()))
                goto fail;
            key = (fds[1].revents & POLLIN) != 0;
            if (!key && (fds[1].revents & (POLLHUP | POLLERR | POLLNVAL)))
                sdk.keyboard_closed = true;
        }
        sdk_check_exit();
        if (sdk.status == SDK_PENDING) {
            if (!sdk_now(&now)) goto fail;
            if (now >= sdk.deadline) goto timeout;
        }
    }
    goto done;
fail:
    sdk.status = SDK_FAIL;
    sdk_terminate();
    goto done;
timeout:
    sdk.status = SDK_TIMEOUT;
    sdk_terminate();
done:
    if (data) *data = sdk.data;
    if (length) *length = sdk.length;
    return key && sdk.status == SDK_PENDING ? SDK_KEY : sdk.status;
}
