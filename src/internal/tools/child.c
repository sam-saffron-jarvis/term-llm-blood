#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/codemode/code.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/mman.h>
#include <inttypes.h>
#include <sys/stat.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHILD_MARKER "TERM_LLM_CHILD"
#define CHILD_ROOT "TERM_LLM_CHILD_ROOT"
#define CHILD_BASE "TERM_LLM_CHILD_BASE"
#define CHILD_PROXY "TERM_LLM_CHILD_PROXY"
#define CHILD_READERS "TERM_LLM_CHILD_READERS"
enum { CHILD_READY_FD = 3, CHILD_ROOT_FD, CHILD_PROGRESS_FD, CHILD_FIRST_TEMP_FD = BACKGROUND_STEER_FD + 1 };

static bool child_root_fd(int fd)
{
    struct stat st;
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & O_PATH) && fstat(fd, &st) == 0 && S_ISDIR(st.st_mode);
}

// The CSV is a native capability representation, not a user-supplied tool list.
static const char *const reader_csv[] = {
    "", "read_file", "glob", "read_file,glob", "grep", "read_file,grep", "glob,grep", "read_file,glob,grep"
};

unsigned tool_workspace_readers(const char *csv)
{
    for (unsigned i = 1; csv && i < sizeof reader_csv / sizeof *reader_csv; ++i)
        if (!strcmp(csv, reader_csv[i])) return i;
    return 0;
}

unsigned tool_workspace_reader(const char *name)
{
    unsigned bit = tool_workspace_readers(name);
    return bit && (bit & (bit - 1)) == 0 ? bit : 0;
}

const char *tool_workspace_csv(unsigned readers)
{
    return readers < sizeof reader_csv / sizeof *reader_csv ? reader_csv[readers] : NULL;
}

const char *tool_child_tools(void)
{
    const char *csv = getenv(CHILD_READERS);
    return tool_workspace_readers(csv) ? csv : NULL;
}

bool tool_child_workspace_valid(void)
{
    const char *root = getenv(CHILD_ROOT);
    return root && tool_child_root_valid(CHILD_ROOT_FD, root);
}

int tool_child_mode(void)
{
    const char *mode = getenv(CHILD_MARKER);
    const char *root = getenv(CHILD_ROOT);
    const char *base = getenv(CHILD_BASE), *proxy = getenv(CHILD_PROXY);
    const char *readers = getenv(CHILD_READERS);
    const char *steer = getenv(BACKGROUND_STEER_ENV);
    // A swarm worker may independently carry the steering marker and is
    // authenticated by its own launch gate, not this ordinary-ask marker.
    if (!mode) return root || base || proxy || readers ? -1 : 0;
    if (!base || !*base || !proxy || (!!*proxy != !strncmp(base, "chatgpt:/", 9))) return -1;
    bool read_scope = strcmp(mode, "read") == 0;
    bool delegated = strcmp(mode, "delegated") == 0;
    bool workspace = strcmp(mode, "workspace") == 0;
    if ((delegated || workspace) && !*proxy) return -1;
    if (steer && ((!delegated && !workspace) || strcmp(steer, "1"))) return -1;
    if (workspace ? !tool_child_tools() : readers != NULL) return -1;
    if (read_scope || workspace) {
        if (!root || root[0] != '/' || !root[1] || !child_root_fd(CHILD_ROOT_FD)) return -1;
    } else if ((!delegated && strcmp(mode, "none") != 0) || root) {
        return -1;
    }
    struct stat st;
    int flags = fcntl(CHILD_PROGRESS_FD, F_GETFL);
    if (flags < 0 || (flags & (O_ACCMODE | O_NONBLOCK | O_PATH)) != (O_WRONLY | O_NONBLOCK) ||
        fstat(CHILD_PROGRESS_FD, &st) < 0 || !S_ISFIFO(st.st_mode)) return -1;
    return workspace ? 4 : read_scope ? 2 : delegated ? 3 : 1;
}

// Ollama has no native proxy session; compare its actual normalized base.
// For ChatGPT, compare the opened native root and reuse the approved mount
// without rediscovery (which could otherwise change the Responses route).
const char *tool_child_base(const char *proposed)
{
    const char *base = getenv(CHILD_BASE), *proxy = getenv(CHILD_PROXY);
    if (!base || !proxy) return NULL;
    if (!*proxy) return strcmp(base, proposed) == 0 ? base : NULL;
    const char *opened = tool_img_root();
    return !*proposed && opened && !strcmp(opened, proxy) ? base : NULL;
}

bool tool_child_ready(bool readable)
{
    static bool reported;
    struct stat st;
    int flags;
    if (reported || (flags = fcntl(CHILD_READY_FD, F_GETFL)) < 0 ||
        (flags & (O_ACCMODE | O_PATH)) != O_WRONLY ||
        fstat(CHILD_READY_FD, &st) < 0 || !S_ISFIFO(st.st_mode)) return false;
    if (readable && !tool_child_root_valid(CHILD_ROOT_FD, getenv(CHILD_ROOT))) return false;
    if (!background_steer_child_attach()) return false;
    const char event = readable ? 'R' : 'N';
    ssize_t n;
    do { n = write(CHILD_READY_FD, &event, 1); } while (n < 0 && errno == EINTR);
    close(CHILD_READY_FD);
    reported = true;
    return n == 1;
}

void tool_child_progress(char event)
{
    int saved = errno;
    int mode = tool_child_mode();
    if ((event == 'R' || event == 'E') && (mode == 2 || mode == 4)) {
        // A reset can retire the reader. A best-effort counter must not kill ask.
        sigset_t pipe, old, pending;
        sigemptyset(&pipe);
        sigaddset(&pipe, SIGPIPE);
        if (pthread_sigmask(SIG_BLOCK, &pipe, &old) == 0) {
            if (sigpending(&pending) == 0) {
                ssize_t n;
                do { n = write(CHILD_PROGRESS_FD, &event, 1); } while (n < 0 && errno == EINTR);
                if (n < 0 && errno == EPIPE && !sigismember(&pending, SIGPIPE)) {
                    const struct timespec zero = {0};
                    while (sigtimedwait(&pipe, NULL, &zero) < 0 && errno == EINTR) {}
                }
            }
            (void)pthread_sigmask(SIG_SETMASK, &old, NULL);
        }
    }
    errno = saved;
}

/* Keep all fork inputs above the destination range, even with closed stdio. */
static int child_raise(int fd)
{
    if (fd < 0 || fd >= CHILD_FIRST_TEMP_FD) return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, CHILD_FIRST_TEMP_FD);
    close(fd);
    return moved;
}

static int child_pipe(int fds[2], int flags)
{
    if (pipe2(fds, O_CLOEXEC | flags) < 0) return -1;
    fds[0] = child_raise(fds[0]);
    fds[1] = child_raise(fds[1]);
    return fds[0] < 0 || fds[1] < 0 ? -1 : 0;
}

/* Allocate the vector before fork; inherit configuration and the same route's
 * credentials, but never carry an old private child context forward. */
static char **child_env(char *mode, char *root, char *base, char *proxy, char *readers, bool steer)
{
    size_t count = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 7, sizeof(*env));
    if (!env) return NULL;
    size_t n = 0;
    for (size_t i = 0; i < count; i++) {
        if (strncmp(environ[i], CHILD_MARKER "=", sizeof(CHILD_MARKER)) != 0 &&
            strncmp(environ[i], CHILD_ROOT "=", sizeof(CHILD_ROOT)) != 0 &&
            strncmp(environ[i], CHILD_BASE "=", sizeof(CHILD_BASE)) != 0 &&
            strncmp(environ[i], CHILD_PROXY "=", sizeof(CHILD_PROXY)) != 0 &&
            strncmp(environ[i], CHILD_READERS "=", sizeof(CHILD_READERS)) != 0 &&
            strncmp(environ[i], BACKGROUND_STEER_ENV "=", sizeof(BACKGROUND_STEER_ENV)) != 0)
            env[n++] = environ[i];
    }
    if (mode) env[n++] = mode;
    if (root) env[n++] = root;
    if (base) env[n++] = base;
    if (proxy) env[n++] = proxy;
    if (readers) env[n++] = readers;
    if (steer) env[n++] = BACKGROUND_STEER_ENV "=1";
    env[n] = NULL;
    return env;
}

static char *child_value(const char *prefix, const char *value)
{
    size_t a = strlen(prefix), b = strlen(value);
    if (b >= SIZE_MAX - a) return NULL;
    char *arg = malloc(a + b + 1);
    if (arg) {
        memcpy(arg, prefix, a);
        memcpy(arg + a, value, b + 1);
    }
    return arg;
}

// Only a native startup receipt commits ordinary agent state. Bound the wait
// even if the executable is alive but stuck before entering its provider loop.
static bool child_started(int fd, char *event)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) < 0) return false;
    const int64_t end = (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000 + 5000;
    struct pollfd pfd = { .fd = fd, .events = POLLIN };
    for (;;) {
        if (clock_gettime(CLOCK_MONOTONIC, &t) < 0) return false;
        int64_t left = end - ((int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000);
        if (left <= 0) return false;
        int r = poll(&pfd, 1, (int)left);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) return false;
        ssize_t n = read(fd, event, 1);
        if (n < 0 && errno == EINTR) continue;
        return n == 1 && (*event == 'R' || *event == 'N');
    }
}

static pid_t child_launch(const char *prompt, const char *system, const char *name,
                          const char *cwd, int rootfd, bool delegated, unsigned workspace,
                          int *outfd, int *progressfd,
                          bool *readable, const char *selector, int steerfd, int *readyfd, const char **err)
{
    /* ask accepts a redirected regular file without a positional operand. */
    const size_t prompt_max = 20 * 1024 * 1024;
    const size_t system_max = 128 * 1024 - 1;
    *outfd = -1;
    if (progressfd) *progressfd = -1;
    bool background = readyfd != NULL;
    if (background) *readyfd = -1;
    size_t len = prompt ? strnlen(prompt, prompt_max + 1) : 0;
    if (!len || len > prompt_max) {
        *err = "invalid child prompt length";
        return -1;
    }
    if (!tool_provider || !*tool_provider) {
        *err = "child requires a selected provider";
        return -1;
    }
    if (!system) system = "";
    if (strnlen(system, system_max + 1) > system_max) {
        *err = "child system message is too large";
        return -1;
    }
    bool ordinary = progressfd != NULL;
    bool read_scope = ordinary && rootfd >= 0 && (!background || workspace);
    if (background && (!delegated || !ordinary || !selector || strncmp(selector, "chatgpt:", 8) ||
                       !selector[8] || steerfd < 0 || !child_root_fd(rootfd))) {
        *err = "invalid background child launch";
        return -1;
    }
    if ((workspace && (!delegated || !read_scope || !tool_workspace_csv(workspace))) ||
        (delegated && (!ordinary || (read_scope && !workspace) || strncmp(tool_provider, "chatgpt:", 8) ||
                       !tool_provider[8] || !tool_base || strncmp(tool_base, "chatgpt:/", 9) || !tool_proxy || !*tool_proxy))) {
        *err = "invalid delegated child launch";
        return -1;
    }
    if (ordinary && (!tool_config || !*tool_config)) {
        const char *base = getenv("XDG_CONFIG_HOME");
        if (!base || !*base) base = getenv("HOME");
        // An inherited relative config root could make changing cwd select a
        // different config and provider endpoint than the parent's.
        if (base && *base && *base != '/') {
            *err = "local child requires an absolute configuration root";
            return -1;
        }
    }
    if (ordinary && (!name || !*name)) {
        *err = "invalid agent name";
        return -1;
    }
    if (read_scope && (!cwd || cwd[0] != '/' || !cwd[1] || !child_root_fd(rootfd) ||
                       (workspace && !tool_child_root_valid(rootfd, cwd)))) {
        *err = "invalid pinned child working directory";
        return -1;
    }
    char *dir = NULL;
    if (!read_scope && !background) {
        dir = tool_path(cwd && *cwd ? cwd : ".", false, false, err);
        if (!dir) return -1;
    }

    *err = ordinary ? "local child startup validation failed" : "cannot start child ask";
    char *agent_arg = NULL, *root_env = NULL, *base_env = NULL, *proxy_env = NULL, *readers_env = NULL, **env = NULL;
    int input = -1, nullfd = -1, pinned = -1, steer_copy = -1;
    int out[2] = {-1, -1}, ready[2] = {-1, -1}, progress[2] = {-1, -1};
    pid_t result = -1;
    if (ordinary && (!tool_base || !*tool_base || !tool_proxy ||
        !(agent_arg = child_value("--agent=", name)) ||
        !(base_env = child_value(CHILD_BASE "=", tool_base)) ||
        !(proxy_env = child_value(CHILD_PROXY "=", tool_proxy)))) goto done;
    if (read_scope && !(root_env = child_value(CHILD_ROOT "=", cwd))) goto done;
    if (workspace && !(readers_env = child_value(CHILD_READERS "=", tool_workspace_csv(workspace)))) goto done;
    env = child_env(ordinary ? (workspace ? CHILD_MARKER "=workspace" : read_scope ? CHILD_MARKER "=read" :
                               delegated ? CHILD_MARKER "=delegated" : CHILD_MARKER "=none") : NULL,
                    root_env, base_env, proxy_env, readers_env, background);
    if (!env) goto done;

    char *argv[13];
    size_t argc = 0;
    argv[argc++] = "term-llm";
    if (tool_config && *tool_config) {
        argv[argc++] = "--config";
        argv[argc++] = (char *)tool_config;
    }
    argv[argc++] = "ask";
    argv[argc++] = "--no-session";
    argv[argc++] = "--text";
    argv[argc++] = "--no-spinner";
    argv[argc++] = "--timeout=120s";
    argv[argc++] = "-p";
    argv[argc++] = (char *)(background ? selector : tool_provider);
    if (ordinary) {
        argv[argc++] = agent_arg;
        argv[argc++] = read_scope && !workspace ? "--tools=read_file" : "--tools=none";
    } else {
        argv[argc++] = "-m";
        argv[argc++] = (char *)system;
    }
    argv[argc] = NULL;

    FILE *tmp = tmpfile();
    if (!tmp) goto done;
    if (fwrite(prompt, 1, len, tmp) == len && fflush(tmp) == 0 && fseek(tmp, 0, SEEK_SET) == 0)
        input = fcntl(fileno(tmp), F_DUPFD_CLOEXEC, CHILD_FIRST_TEMP_FD);
    fclose(tmp);
    if (input < 0 || child_pipe(out, 0) || child_pipe(ready, background ? O_NONBLOCK : 0) || fcntl(out[0], F_SETFL, O_NONBLOCK) < 0)
        goto done;
    if (ordinary) {
        nullfd = child_raise(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW));
        if (nullfd < 0 || child_pipe(progress, O_NONBLOCK)) goto done;
    }
    if (read_scope || background) {
        pinned = fcntl(rootfd, F_DUPFD_CLOEXEC, CHILD_FIRST_TEMP_FD);
        if (pinned < 0) goto done;
    }

    if (background && (steer_copy = fcntl(steerfd, F_DUPFD_CLOEXEC, CHILD_FIRST_TEMP_FD)) < 0) goto done;

    pid_t owner = getpid();
    pid_t pid = fork();
    if (pid < 0) goto done;
    if (pid == 0) {
        int report = ready[1];
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 || getppid() != owner || setsid() < 0 ||
            (pinned >= 0 ? fchdir(pinned) : chdir(dir)) < 0 || dup2(input, STDIN_FILENO) < 0 ||
            dup2(out[1], STDOUT_FILENO) < 0 || dup2(ordinary ? nullfd : out[1], STDERR_FILENO) < 0 ||
            dup3(report, CHILD_READY_FD, ordinary ? 0 : O_CLOEXEC) < 0)
            goto child_fail;
        report = CHILD_READY_FD;
        if (read_scope) {
            if (dup2(pinned, CHILD_ROOT_FD) < 0) goto child_fail;
        } else {
            close(CHILD_ROOT_FD);
        }
        if (ordinary) {
            if (dup2(progress[1], CHILD_PROGRESS_FD) < 0) goto child_fail;
        } else {
            close(CHILD_PROGRESS_FD);
        }
        if (background) {
            if (dup2(steer_copy, BACKGROUND_STEER_FD) < 0) goto child_fail;
        } else {
            close(BACKGROUND_STEER_FD);
        }
        if (close_range(CHILD_FIRST_TEMP_FD, ~0u, 0) < 0) goto child_fail;

        sigset_t empty;
        sigemptyset(&empty);
        if (signal(SIGINT, SIG_DFL) == SIG_ERR || signal(SIGTERM, SIG_DFL) == SIG_ERR ||
            signal(SIGPIPE, SIG_DFL) == SIG_ERR || sigprocmask(SIG_SETMASK, &empty, NULL) < 0)
            goto child_fail;
        execve("/proc/self/exe", argv, env);
child_fail:
        while (write(report, "!", 1) < 0 && errno == EINTR) {}
        _exit(127);
    }

    close(ready[1]);
    ready[1] = -1;
    // Jobs retain the exec handshake. Named agents must prove that ask has
    // validated the child profile, transport, and effective tool ceiling.
    char byte;
    bool started;
    if (background) {
        // The parent monitor owns this nonblocking startup gate. Ask cannot
        // issue a request until it has validated the profile, route and tools.
        *readyfd = ready[0];
        ready[0] = -1;
        started = true;
    } else if (ordinary) {
        started = child_started(ready[0], &byte) && (workspace ? byte == 'R' : byte == 'N' || read_scope);
        if (started) *readable = byte == 'R';
    } else {
        ssize_t n;
        do { n = read(ready[0], &byte, 1); } while (n < 0 && errno == EINTR);
        started = n == 0;
    }
    if (!started) {
        if (kill(-pid, SIGKILL) < 0) (void)kill(pid, SIGKILL);
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
        goto done;
    }
    *outfd = out[0];
    out[0] = -1;
    if (ordinary) {
        *progressfd = progress[0];
        progress[0] = -1;
    }
    *err = NULL;
    result = pid;

done:
    if (input >= 0) close(input);
    if (nullfd >= 0) close(nullfd);
    if (pinned >= 0) close(pinned);
    if (steer_copy >= 0) close(steer_copy);
    for (size_t i = 0; i < 2; i++) {
        if (out[i] >= 0) close(out[i]);
        if (ready[i] >= 0) close(ready[i]);
        if (progress[i] >= 0) close(progress[i]);
    }
    free(env);
    free(readers_env);
    free(proxy_env);
    free(base_env);
    free(root_env);
    free(agent_arg);
    free(dir);
    return result;
}

pid_t tool_child(const char *prompt, const char *system, const char *cwd, int *outfd, const char **err)
{
    return child_launch(prompt, system, NULL, cwd, -1, false, 0, outfd, NULL, NULL, NULL, -1, NULL, err);
}

pid_t tool_child_agent(const char *prompt, const char *name, const char *cwd, int rootfd, bool delegated, unsigned workspace,
                     int *outfd, int *progressfd, bool *readable, const char **err)
{
    return child_launch(prompt, NULL, name, cwd, rootfd, delegated, workspace, outfd, progressfd, readable, NULL, -1, NULL, err);
}

pid_t background_child_launch(const char *prompt, const char *name, const char *cwd, int anchor,
                      unsigned workspace, const char *selector, int steerfd,
                      int *outfd, int *progressfd, int *readyfd, const char **err)
{
    return child_launch(prompt, NULL, name, cwd, anchor, true, workspace,
                        outfd, progressfd, NULL, selector, steerfd, readyfd, err);
}

// CLI child processes run the ordinary ask engine in a private invocation.
// This transport owns only process lifetime, framing, and the steering mailbox.
#define RUNTIME_MARKER "TERM_LLM_CHILD_RUNTIME"
#define RUNTIME_BOARD "TERM_LLM_CHILD_RUNTIME_BOARD"
#define RUNTIME_MANIFEST "term-agent-manifest"
enum { RUNTIME_JOB = 3, RUNTIME_READY = 4, RUNTIME_APPROVAL = 5, RUNTIME_BOARD_FD = 7, RUNTIME_TEMP = 8,
       RUNTIME_SEALS = F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW,
       RUNTIME_MAX_MANIFEST = 2 * 1024 * 1024 - 1, RUNTIME_MAX_LINE = 1024 * 1024,
       RUNTIME_MAX_HISTORY = 512 * 1024,
       RUNTIME_MAX_OUTPUT = 192 * 1024, RUNTIME_MAX_APPROVAL = 8192 };

struct runtime_child {
    struct runtime_child *next;
    uint64_t id;
    pid_t pid;
    int output, ready, approval;
    char *agent, *cwd, *approval_buf;
    size_t approval_used;
    uint64_t approval_expires_ms;
    bool approval_pending, approval_web;
    bool started, done, cancelled, complete, line_overflow;
    background_steer *steer;
    size_t used, allocated, text_len;
    uint64_t turns;
    size_t committed_text;
    json_t *model_handover;
    char *line, *text, *error, *history;
};
static struct runtime_child *runtime_children;
static uint64_t runtime_id;
static bool runtime_atexit;
static bool runtime_validated;
static int approval_fd = -1;
static json_t *approval_call;
static bool approval_allowed;

static bool approval_terminal(void)
{
    return isatty(STDIN_FILENO) && isatty(STDERR_FILENO);
}

static uint64_t approval_now_ms(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now) < 0) return UINT64_MAX;
    return (uint64_t)now.tv_sec * 1000 + (uint64_t)now.tv_nsec / 1000000;
}

static bool runtime_fd(int fd, const char *name, int required, int forbidden)
{
    struct stat st;
    int seals = fcntl(fd, F_GET_SEALS);
    if (seals < 0 || (seals & required) != required || (seals & forbidden) ||
        fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size <= 0) return false;
#ifdef __APPLE__
    return term_mac_memfd_named(fd, name);
#else
    char path[32], target[96], expected[96];
    snprintf(path, sizeof path, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, target, sizeof target - 1);
    if (n < 0 || n == (ssize_t)sizeof target - 1) return false;
    target[n] = 0;
    snprintf(expected, sizeof expected, "/memfd:%s (deleted)", name);
    return !strcmp(expected, target);
#endif
}

static void runtime_close_fd(int *fd)
{
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static int runtime_raise(int fd)
{
    if (fd < 0 || fd >= RUNTIME_TEMP) return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, RUNTIME_TEMP);
    close(fd);
    return moved;
}

static bool runtime_pipe(int fds[2])
{
    if (pipe2(fds, O_CLOEXEC) < 0) return false;
    fds[0] = runtime_raise(fds[0]);
    fds[1] = runtime_raise(fds[1]);
    return fds[0] >= 0 && fds[1] >= 0 && fcntl(fds[0], F_SETFL, O_NONBLOCK) == 0;
}

static bool runtime_write(int fd, const char *text, size_t len)
{
    while (len) {
        ssize_t n = write(fd, text, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        text += n;
        len -= (size_t)n;
    }
    return true;
}

static void runtime_interrupt(struct runtime_child *child)
{
    if (child->pid <= 0 || child->cancelled) return;
    child->cancelled = true;
    background_steer_seal(child->steer);
    runtime_close_fd(&child->approval);
    // The shared engine's signal watcher lets live shell dispatch retire its
    // separate subprocess group before this worker is forcibly stopped.
    (void)kill(child->pid, SIGTERM);
}

static void runtime_kill(struct runtime_child *child)
{
    if (child->pid <= 0) return;
    runtime_interrupt(child);
    for (unsigned i = 0; i < 20; ++i) {
        siginfo_t info = {0};
        if (waitid(P_PID, (id_t)child->pid, &info, WEXITED | WNOHANG | WNOWAIT) == 0) {
            if (info.si_pid) return;
        } else if (errno == ECHILD) {
            child->pid = 0;
            return;
        } else if (errno != EINTR) break;
        const struct timespec pause = { .tv_nsec = 10000000 };
        (void)nanosleep(&pause, NULL);
    }
    if (kill(-child->pid, SIGKILL) < 0) (void)kill(child->pid, SIGKILL);
    if (!child->error) child->error = strdup("child outcome_unknown after forced cancellation; do not retry");
}

static void runtime_free(struct runtime_child *child)
{
    runtime_kill(child);
    if (child->pid > 0) while (waitpid(child->pid, NULL, 0) < 0 && errno == EINTR) {}
    runtime_close_fd(&child->ready);
    runtime_close_fd(&child->output);
    runtime_close_fd(&child->approval);
    free(child->agent);
    free(child->cwd);
    free(child->approval_buf);
    background_steer_destroy(child->steer);
    free(child->line);
    free(child->text);
    free(child->error);
    free(child->history);
    json_decref(child->model_handover);
    free(child);
}

static void runtime_close(void)
{
    for (struct runtime_child *child = runtime_children; child; child = child->next) runtime_interrupt(child);
    while (runtime_children) {
        struct runtime_child *child = runtime_children;
        runtime_children = child->next;
        runtime_free(child);
    }
}

static char **runtime_env(bool board)
{
    size_t count = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 4, sizeof(*env));
    if (!env) return NULL;
    size_t n = 0;
    for (size_t i = 0; i < count; i++) {
        if (!strncmp(environ[i], RUNTIME_MARKER "=", sizeof(RUNTIME_MARKER)) ||
            !strncmp(environ[i], RUNTIME_BOARD "=", sizeof(RUNTIME_BOARD)) ||
            !strncmp(environ[i], BACKGROUND_STEER_ENV "=", sizeof(BACKGROUND_STEER_ENV))) continue;
        env[n++] = environ[i];
    }
    env[n++] = RUNTIME_MARKER "=1";
    env[n++] = BACKGROUND_STEER_ENV "=1";
    if (board) env[n++] = RUNTIME_BOARD "=1";
    return env;
}

static struct runtime_child *runtime_start(const char *wire, const char **error)
{
    *error = "invalid child process request";
    if (!wire || tool_child_mode() != 0 || runtime_id == UINT64_MAX) return NULL;
    json_t *request = json_loads(wire, JSON_REJECT_DUPLICATES, NULL);
    if (!request) return NULL;
    json_t *manifest = json_object_get(request, "child");
    const char *agent = tool_str(manifest, "agent"), *route = tool_str(manifest, "route");
    const char *prompt = tool_str(request, "prompt"), *cwd = tool_str(request, "cwd");
    const char *config = tool_str(request, "config_path");
    json_int_t board = json_integer_value(json_object_get(request, "board_fd"));
    json_int_t approval_budget = json_integer_value(json_object_get(request,"approval_budget_ms"));
    struct runtime_child *child = NULL, *result = NULL;
    char *packet = NULL, *agent_arg = NULL, *absolute_config = NULL, **env = NULL;
    int job = -1, input = -1, dir = -1, stderr_fd = -1, mailbox = -1, board_copy = -1;
    int output[2] = {-1,-1}, ready[2] = {-1,-1}, approval[2] = {-1,-1};
    if (!agent || !*agent || !route || !*route || !prompt || !*prompt || !cwd || !config ||
        strlen(prompt) > 20 * 1024 * 1024 || approval_budget < 0 || board < -1 || board > INT32_MAX) goto done;
    if (board >= 0 && !runtime_fd((int)board, "term-swarm-board", RUNTIME_SEALS, F_SEAL_WRITE)) goto done;
    *error = "unable to start child process";
    if (!runtime_atexit) {
        if (atexit(runtime_close)) goto done;
        runtime_atexit = true;
    }
    child = calloc(1,sizeof(*child));
    if (!child) goto done;
    child->ready = child->output = child->approval = -1;
    child->approval_web = json_is_true(json_object_get(request, "web_approval"));
    if (approval_terminal() || child->approval_web) {
        // No named endpoint or environment token. Only this fork inherits one
        // endpoint; all unrelated descriptors are closed before exec.
        if (approval_budget) {
            uint64_t now = approval_now_ms();
            if ((uint64_t)approval_budget >= UINT64_MAX - now) goto done;
            child->approval_expires_ms = now + (uint64_t)approval_budget;
        }
        child->agent = strdup(agent);
        child->cwd = strdup(cwd);
        child->approval_buf = malloc(RUNTIME_MAX_APPROVAL);
        if (!child->agent || !child->cwd || !child->approval_buf ||
            socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, approval) < 0) goto done;
        approval[0] = runtime_raise(approval[0]);
        approval[1] = runtime_raise(approval[1]);
        if (approval[0] < 0 || approval[1] < 0) goto done;
    }
    child->steer = background_steer_create(&mailbox);
    mailbox = runtime_raise(mailbox);
    if (!child->steer || mailbox < 0) goto done;
    if (board >= 0) {
        board_copy = fcntl((int)board, F_DUPFD_CLOEXEC, RUNTIME_TEMP);
        if (board_copy < 0) goto done;
    }
    if (*config && config[0] != '/') {
        char *here = getcwd(NULL, 0);
        if (!here) goto done;
        int n = asprintf(&absolute_config, "%s/%s", here, config);
        free(here);
        if (n < 0) goto done;
        config = absolute_config;
    }
    dir = runtime_raise(tool_private_child_pin(cwd,error));
    stderr_fd = runtime_raise(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW));
    job = runtime_raise(memfd_create(RUNTIME_MANIFEST, MFD_ALLOW_SEALING | MFD_CLOEXEC));
    input = runtime_raise(memfd_create("term-agent-prompt", MFD_ALLOW_SEALING | MFD_CLOEXEC));
    if (json_object_set_new(manifest,"approval_channel",json_boolean(approval[1] >= 0))) goto done;
    packet = json_dumps(manifest, JSON_COMPACT);
    agent_arg = child_value("--agent=", agent);
    env = runtime_env(board >= 0);
    if (dir < 0 || stderr_fd < 0 || job < 0 || input < 0 || !packet || !agent_arg || !env ||
        strlen(packet) > RUNTIME_MAX_MANIFEST || !runtime_write(job,packet,strlen(packet)) ||
        fcntl(job,F_ADD_SEALS,RUNTIME_SEALS | F_SEAL_WRITE) < 0 ||
        !runtime_write(input,prompt,strlen(prompt)) || lseek(input,0,SEEK_SET) < 0 ||
        fcntl(input,F_ADD_SEALS,RUNTIME_SEALS | F_SEAL_WRITE) < 0 ||
        !runtime_pipe(output) || !runtime_pipe(ready)) goto done;
    char *argv[12];
    size_t argc = 0;
    argv[argc++] = "term-llm";
    if (*config) { argv[argc++] = "--config"; argv[argc++] = (char *)config; }
    argv[argc++] = "ask";
    argv[argc++] = "--no-session";
    argv[argc++] = "--json";
    argv[argc++] = "--no-spinner";
    argv[argc++] = "-p";
    argv[argc++] = (char *)route;
    argv[argc++] = agent_arg;
    argv[argc] = NULL;
    const pid_t parent = getpid();
    pid_t pid = fork();
    if (pid < 0) goto done;
    if (!pid) {
        if (prctl(PR_SET_PDEATHSIG,SIGKILL) < 0 || getppid() != parent || setsid() < 0 ||
            fchdir(dir) < 0 || dup2(input,0) < 0 || dup2(output[1],1) < 0 || dup2(stderr_fd,2) < 0 ||
            dup2(job,RUNTIME_JOB) < 0 || dup2(ready[1],RUNTIME_READY) < 0 || dup2(mailbox,BACKGROUND_STEER_FD) < 0)
            _exit(127);
        if (approval[1] >= 0) { if (dup2(approval[1], RUNTIME_APPROVAL) < 0) _exit(127); }
        else close(RUNTIME_APPROVAL);
        if (board_copy >= 0) { if (dup2(board_copy,RUNTIME_BOARD_FD) < 0) _exit(127); }
        else close(RUNTIME_BOARD_FD);
        if (close_range(RUNTIME_TEMP,~0u,0) < 0) _exit(127);
        sigset_t empty;
        sigemptyset(&empty);
        if (signal(SIGPIPE,SIG_DFL) == SIG_ERR || signal(SIGINT,SIG_DFL) == SIG_ERR ||
            signal(SIGTERM,SIG_DFL) == SIG_ERR || sigprocmask(SIG_SETMASK,&empty,NULL) < 0) _exit(127);
        execve("/proc/self/exe",argv,env);
        _exit(127);
    }
    child->pid = pid;
    child->id = ++runtime_id;
    child->output = output[0]; output[0] = -1;
    child->ready = ready[0]; ready[0] = -1;
    child->approval = approval[0]; approval[0] = -1;
    child->next = runtime_children;
    runtime_children = child;
    result = child;
done:
    if (!result && child) runtime_free(child);
    runtime_close_fd(&job); runtime_close_fd(&input); runtime_close_fd(&dir);
    runtime_close_fd(&stderr_fd); runtime_close_fd(&mailbox); runtime_close_fd(&board_copy);
    for (size_t i = 0; i < 2; i++) { runtime_close_fd(&ready[i]); runtime_close_fd(&output[i]); }
    runtime_close_fd(&approval[0]); runtime_close_fd(&approval[1]);
    free(env); free(agent_arg); free(packet); free(absolute_config); json_decref(request);
    return result;
}

static void runtime_line(struct runtime_child *child)
{
    if (child->line_overflow || !child->used) return;
    json_t *event = json_loadb(child->line, child->used, JSON_REJECT_DUPLICATES, NULL);
    if (!event) return;
    const char *kind = tool_str(event,"type");
    if (kind && !strcmp(kind,"text.delta")) {
        const char *text = tool_str(event,"text");
        size_t n = text ? strlen(text) : 0;
        if (n && n <= RUNTIME_MAX_OUTPUT - child->text_len) {
            char *joined = realloc(child->text,child->text_len + n + 1);
            if (joined) {
                memcpy(joined + child->text_len,text,n + 1);
                child->text = joined;
                child->text_len += n;
            }
        }
    } else if (kind && !strcmp(kind,"stats")) {
        json_int_t n = json_integer_value(json_object_get(event,"llm_calls"));
        if (n >= 0) child->turns = (uint64_t)n;
    } else if (kind && !strcmp(kind,"attempt.discard")) {
        child->text_len = child->committed_text;
        if (child->text) child->text[child->text_len] = '\0';
    } else if (kind && !strcmp(kind,"model.switch")) {
        const char *strategy = tool_str(event,"strategy");
        const char *to_model = tool_str(event,"to_model");
        if (strategy && !strcmp(strategy,"refusal") && to_model && *to_model) {
            json_decref(child->model_handover);
            child->model_handover = json_incref(event);
        }
    } else if (kind && !strcmp(kind,"child.history")) {
        child->committed_text = child->text_len;
        json_t *history = json_object_get(event,"messages");
        char *checkpoint = json_is_array(history) ? json_dumps(history,JSON_COMPACT) : NULL;
        free(child->history);
        child->history = NULL;
        if (checkpoint && strlen(checkpoint) <= RUNTIME_MAX_HISTORY) child->history = checkpoint;
        else free(checkpoint);
    } else if (kind && !strcmp(kind,"done")) {
        child->complete = true;
    } else if (kind && !strcmp(kind,"error")) {
        const char *message = tool_str(event,"message");
        if (message) { free(child->error); child->error = strdup(message); }
    }
    json_decref(event);
}

static void runtime_pump(struct runtime_child *child)
{
    if (child->done) return;
    if (child->ready >= 0) {
        char c;
        ssize_t n = read(child->ready,&c,1);
        if (n == 1 && c == 'R') child->started = true;
        if (n >= 0) runtime_close_fd(&child->ready);
    }
    if (child->output >= 0) for (unsigned i = 0; i < 32; i++) {
        char buf[8192];
        ssize_t n = read(child->output,buf,sizeof buf);
        if (n == 0) { runtime_close_fd(&child->output); break; }
        if (n < 0) { if (errno == EINTR) continue; break; }
        for (ssize_t j = 0; j < n; j++) {
            if (buf[j] == '\n') {
                runtime_line(child);
                child->used = 0;
                child->line_overflow = false;
            } else if (!child->line_overflow) {
                if (child->used == child->allocated && child->allocated < RUNTIME_MAX_LINE) {
                    size_t cap = child->allocated ? child->allocated * 2 : 8192;
                    char *line = realloc(child->line,cap);
                    if (line) { child->line = line; child->allocated = cap; }
                }
                if (child->used < child->allocated) child->line[child->used++] = buf[j];
                else child->line_overflow = true;
            }
        }
    }
    if (child->output >= 0) return;
    int status;
    pid_t pid = waitpid(child->pid,&status,WNOHANG);
    if (pid == 0 || (pid < 0 && errno == EINTR)) return;
    child->pid = 0;
    child->done = true;
    runtime_close_fd(&child->approval);
    background_steer_seal(child->steer);
    if (!child->cancelled && !(pid > 0 && WIFEXITED(status) && WEXITSTATUS(status) == 0 && child->started && child->complete) && !child->error)
        child->error = strdup(child->started ? "child process outcome_unknown" : "child startup failed");
}

static uint64_t runtime_reply(bool ok, const char *text, uint8_t *out, size_t cap)
{
    size_t len = strlen(text);
    if (len >= cap) return 0;
    out[0] = ok ? '+' : '-';
    memcpy(out + 1,text,len);
    return len + 1;
}

static uint64_t runtime_manifest(uint8_t *out, size_t cap)
{
    const char *marker = getenv(RUNTIME_MARKER), *board = getenv(RUNTIME_BOARD);
    if (!marker && !board) return runtime_reply(true,"",out,cap);
    struct stat st, ready;
    int flags = fcntl(RUNTIME_READY,F_GETFL);
    if (runtime_validated || !marker || strcmp(marker,"1") || tool_child_mode() != 0 ||
        !runtime_fd(RUNTIME_JOB,RUNTIME_MANIFEST,RUNTIME_SEALS | F_SEAL_WRITE,0) ||
        (board && (strcmp(board,"1") || !runtime_fd(RUNTIME_BOARD_FD,"term-swarm-board",RUNTIME_SEALS,F_SEAL_WRITE))) ||
        fstat(RUNTIME_JOB,&st) < 0 || (uint64_t)st.st_size > RUNTIME_MAX_MANIFEST || (uint64_t)st.st_size >= cap ||
        flags < 0 || (flags & O_ACCMODE) != O_WRONLY || fstat(RUNTIME_READY,&ready) < 0 || !S_ISFIFO(ready.st_mode) ||
        !background_steer_child_attach()) return runtime_reply(false,"invalid private child launch",out,cap);
    ssize_t n = pread(RUNTIME_JOB,out+1,(size_t)st.st_size,0);
    if (n != st.st_size) return runtime_reply(false,"cannot read private child launch",out,cap);
    if ((board && fcntl(RUNTIME_BOARD_FD,F_SETFD,FD_CLOEXEC) < 0) ||
        fcntl(RUNTIME_READY,F_SETFD,FD_CLOEXEC) < 0)
        return runtime_reply(false,"cannot protect private child descriptors",out,cap);
    json_t *manifest = json_loadb((const char *)out + 1,(size_t)n,JSON_REJECT_DUPLICATES,NULL);
    json_t *channel = json_object_get(manifest,"approval_channel");
    bool valid_channel = json_is_boolean(channel), has_channel = json_is_true(channel);
    json_decref(manifest);
    if (!valid_channel) return runtime_reply(false,"invalid private child approval descriptor",out,cap);
    if (has_channel) {
        int type = 0;
        socklen_t size = sizeof(type);
        struct sockaddr_storage peer;
        socklen_t peer_size = sizeof(peer);
        if (getsockopt(RUNTIME_APPROVAL, SOL_SOCKET, SO_TYPE, &type, &size) < 0 || type != SOCK_STREAM ||
            getpeername(RUNTIME_APPROVAL, (struct sockaddr *)&peer, &peer_size) < 0 || peer.ss_family != AF_UNIX ||
            fcntl(RUNTIME_APPROVAL, F_SETFD, FD_CLOEXEC) < 0)
            return runtime_reply(false,"invalid private child approval descriptor",out,cap);
        approval_fd = RUNTIME_APPROVAL;
    }
    close(RUNTIME_JOB);
    unsetenv(RUNTIME_MARKER);
    unsetenv(RUNTIME_BOARD);
    unsetenv(BACKGROUND_STEER_ENV);
    runtime_validated = true;
    tool_exec_private_scope();
    out[0] = '+';
    return (uint64_t)n + 1;
}

// One outstanding request per child. Delimit compact JSON by LF and close on
// protocol errors, partial sends, or cancellation: a late yes cannot be reused.
static bool approval_shape(json_t *call)
{
    if (!json_is_object(call) || tool_validate_name(json_object_get(call,"name"),NULL) != 0 ||
        !json_is_object(json_object_get(call,"arguments"))) return false;
    if (json_object_size(call) == 2) return true;
    const char *id = tool_str(call,"call_id"), *name = tool_str(call,"name");
    return json_object_size(call) == 3 && id && *id &&
        strlen(id) == json_string_length(json_object_get(call,"call_id")) &&
        (!strcmp(name,"view_image") || !strcmp(name,"inspect_media"));
}

static void approval_abort(void)
{
    runtime_close_fd(&approval_fd);
    json_decref(approval_call);
    approval_call = NULL;
    approval_allowed = false;
}

bool tool_child_approval_available(void) { return runtime_validated && approval_fd >= 0; }

bool tool_child_take_approval(json_t *call)
{
    if (!runtime_validated || approval_fd < 0 || !approval_allowed || cm_local_stop()) return false;
    approval_allowed = false;
    // A parent that has already shut down cannot authorize new work.
    char byte;
    ssize_t n = recv(approval_fd,&byte,1,MSG_PEEK | MSG_DONTWAIT);
    bool ok = n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) && json_equal(call,approval_call);
    json_decref(approval_call);
    approval_call = NULL;
    return ok;
}

static bool approval_send(const uint8_t *data, size_t len)
{
    if (!runtime_validated || approval_fd < 0 || len >= RUNTIME_MAX_APPROVAL) return false;
    if (approval_call && !approval_allowed) { approval_abort(); return false; }
    json_decref(approval_call);
    approval_allowed = false;
    approval_call = json_loadb((const char *)data,len,JSON_REJECT_DUPLICATES,NULL);
    char *wire = approval_shape(approval_call) ? json_dumps(approval_call,JSON_COMPACT | JSON_ENSURE_ASCII) : NULL;
    size_t n = wire ? strlen(wire) : 0;
    bool ok = false;
    if (n && n < RUNTIME_MAX_APPROVAL) {
        wire[n++] = '\n';
        ok = send(approval_fd,wire,n,MSG_DONTWAIT | MSG_NOSIGNAL) == (ssize_t)n;
    }
    free(wire);
    if (!ok) approval_abort();
    return ok;
}

static const char *approval_read(void)
{
    if (cm_local_stop()) { approval_abort(); return "denied"; }
    if (approval_fd < 0 || !approval_call || approval_allowed) return "denied";
    char answer[2];
    ssize_t n = recv(approval_fd,answer,sizeof answer,MSG_DONTWAIT);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return "pending";
    if (n == 1 && answer[0] == 'y') { approval_allowed = true; return "allowed"; }
    if (n == 1 && answer[0] == 'n') { json_decref(approval_call); approval_call = NULL; }
    else approval_abort();
    return "denied";
}

static bool approval_endpoint(struct runtime_child *child)
{
    if (child->approval < 0 || child->cancelled || child->done) return false;
    if ((!approval_terminal() && !child->approval_web) || (child->approval_expires_ms && approval_now_ms() >= child->approval_expires_ms)) {
        runtime_close_fd(&child->approval);
        return false;
    }
    return true;
}

static bool approval_waiting(struct runtime_child *child)
{
    if (!approval_endpoint(child)) return false;
    char byte;
    return child->approval_pending || child->approval_used || recv(child->approval,&byte,1,MSG_PEEK | MSG_DONTWAIT) > 0;
}

static bool approval_live(struct runtime_child *child)
{
    if (!approval_endpoint(child) || !child->approval_pending) return false;
    char byte;
    ssize_t n = recv(child->approval,&byte,1,MSG_PEEK | MSG_DONTWAIT);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return true;
    // While a decision is pending any unexpected additional input is invalid.
    runtime_close_fd(&child->approval);
    return false;
}

static uint64_t approval_next(const uint8_t *only, size_t len, uint8_t *out, size_t cap)
{
    for (struct runtime_child *child = runtime_children; child; child = child->next) {
        char id[32];
        int id_len = snprintf(id,sizeof id,"%" PRIu64,child->id);
        if ((len && (len != (size_t)id_len || memcmp(only,id,len))) || !approval_endpoint(child) || child->approval_pending) continue;
        ssize_t n = recv(child->approval,child->approval_buf + child->approval_used,
            RUNTIME_MAX_APPROVAL - child->approval_used,MSG_DONTWAIT);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
        if (n <= 0) { runtime_close_fd(&child->approval); continue; }
        child->approval_used += (size_t)n;
        char *end = memchr(child->approval_buf,'\n',child->approval_used);
        if (!end && child->approval_used < RUNTIME_MAX_APPROVAL) continue;
        json_t *call = end == child->approval_buf + child->approval_used - 1 ?
            json_loadb(child->approval_buf,child->approval_used-1,JSON_REJECT_DUPLICATES,NULL) : NULL;
        json_t *prompt = approval_shape(call) ? json_pack("{s:s,s:s,s:s,s:O}",
            "id",id,"agent",child->agent,"cwd",child->cwd,"call",call) : NULL;
        char *wire = prompt ? json_dumps(prompt,JSON_COMPACT | JSON_ENSURE_ASCII) : NULL;
        uint64_t size = wire ? runtime_reply(true,wire,out,cap) : 0;
        free(wire);
        json_decref(prompt);
        json_decref(call);
        child->approval_used = 0;
        if (!size) { runtime_close_fd(&child->approval); continue; }
        child->approval_pending = true;
        return size;
    }
    return runtime_reply(true,"",out,cap);
}

uint64_t term_child_runtime(const uint8_t *op, size_t op_len, const uint8_t *payload, size_t len, uint8_t *out, size_t cap)
{
#define RUNTIME_OP(s) (op_len == sizeof(s)-1 && !memcmp(op,s,sizeof(s)-1))
    if (RUNTIME_OP("manifest")) return runtime_manifest(out,cap);
    if (RUNTIME_OP("approval_available")) return runtime_reply(tool_child_approval_available(),"",out,cap);
    if (RUNTIME_OP("approval_take")) {
        json_t *call = len < RUNTIME_MAX_APPROVAL ? json_loadb((const char *)payload,len,JSON_REJECT_DUPLICATES,NULL) : NULL;
        bool ok = approval_shape(call) && tool_child_take_approval(call);
        json_decref(call);
        return runtime_reply(ok,"",out,cap);
    }
    if (RUNTIME_OP("approval_send")) return runtime_reply(approval_send(payload,len),"",out,cap);
    if (RUNTIME_OP("approval_read")) return runtime_reply(true,approval_read(),out,cap);
    if (RUNTIME_OP("approval_abort")) { approval_abort(); return runtime_reply(true,"",out,cap); }
    if (RUNTIME_OP("approval_next")) return approval_next(payload,len,out,cap);
    if (RUNTIME_OP("ready")) {
        if (!runtime_validated || write(RUNTIME_READY,"R",1) != 1) return runtime_reply(false,"child startup acknowledgement failed",out,cap);
        close(RUNTIME_READY);
        return runtime_reply(true,"",out,cap);
    }
    if (RUNTIME_OP("cwd")) {
        char *path = getcwd(NULL,0);
        uint64_t n = runtime_reply(path != NULL,path ? path : "cannot resolve working directory",out,cap);
        free(path);
        return n;
    }
    if (RUNTIME_OP("active")) {
        uint64_t count = 0;
        for (struct runtime_child *child = runtime_children; child; child = child->next) {
            runtime_pump(child);
            if (!child->done) count++;
        }
        char text[32];
        snprintf(text,sizeof text,"%" PRIu64,count);
        return runtime_reply(true,text,out,cap);
    }
    if (RUNTIME_OP("close")) { runtime_close(); return runtime_reply(true,"",out,cap); }
    if (len > 24*1024*1024 || memchr(payload,0,len)) return runtime_reply(false,"invalid child runtime request",out,cap);
    char *raw = strndup((const char *)payload,len);
    if (!raw) return runtime_reply(false,"child runtime allocation failed",out,cap);
    uint64_t n;
    if (RUNTIME_OP("start")) {
        const char *err = NULL;
        struct runtime_child *child = cap >= 32 ? runtime_start(raw,&err) : NULL;
        char id[32];
        if (child) snprintf(id,sizeof id,"%" PRIu64,child->id);
        n = runtime_reply(child != NULL,child ? id : err ? err : "child launch response too small",out,cap);
    } else {
        bool object = RUNTIME_OP("steer") || RUNTIME_OP("approval_reply");
        json_t *steer = object ? json_loads(raw,JSON_REJECT_DUPLICATES,NULL) : NULL;
        const char *id = object ? tool_str(steer,"id") : raw;
        char *end = NULL;
        uint64_t key = id ? strtoull(id,&end,10) : 0;
        struct runtime_child **slot = &runtime_children;
        while (*slot && (*slot)->id != key) slot = &(*slot)->next;
        struct runtime_child *child = *slot;
        if (!child || !end || *end) n = runtime_reply(false,"unknown child process generation",out,cap);
        else if (RUNTIME_OP("approval_live")) n = runtime_reply(approval_live(child),"",out,cap);
        else if (RUNTIME_OP("approval_reply")) {
            bool live = approval_live(child);
            child->approval_pending = false;
            char key = json_is_true(json_object_get(steer,"allow")) ? 'y' : 'n';
            bool ok = live && send(child->approval,&key,1,MSG_DONTWAIT | MSG_NOSIGNAL) == 1;
            if (!ok) runtime_close_fd(&child->approval);
            n = runtime_reply(ok,"",out,cap);
        } else if (RUNTIME_OP("cancel")) {
            runtime_pump(child);
            runtime_kill(child);
            n = runtime_reply(true,"",out,cap);
        } else if (RUNTIME_OP("steer")) {
            runtime_pump(child);
            const char *text = tool_str(steer,"prompt");
            uint64_t seq = 0;
            int r = text ? background_steer_submit(child->steer,(const uint8_t *)text,strlen(text),&seq) : -2;
            char token[64];
            if (r == 1) snprintf(token,sizeof token,"st%llu",(unsigned long long)seq);
            n = runtime_reply(r == 1 || r == 0 || r == -1,
                r == 1 ? token : r == 0 || r == -1 ? "undelivered" : "invalid steering instruction",out,cap);
        } else if (RUNTIME_OP("poll") || RUNTIME_OP("collect") || RUNTIME_OP("observe")) {
            runtime_pump(child);
            if (!child->done && !RUNTIME_OP("observe")) n = runtime_reply(true,"",out,cap);
            else {
                const char *status = !child->done ? (approval_waiting(child) ? "awaiting_approval" : child->started ? "running" : "queued") :
                    child->cancelled ? "cancelled" :
                    child->error && !strncmp(child->error,"agentic loop exceeded max turns (",sizeof("agentic loop exceeded max turns (")-1) ? "turn_limit" :
                    child->error ? "failed" : "completed";
                uint64_t steering_ack = 0;
                background_steer_state(child->steer,NULL,&steering_ack);
                json_t *result = json_pack("{s:s,s:b,s:s,s:s,s:I,s:s,s:I}","status",status,"started",child->started,
                    "output",child->done && child->text ? child->text : "","error",child->done && child->error ? child->error : "",
                    "turns",(json_int_t)child->turns,"history",child->done && child->history ? child->history : "",
                    "steering_ack",(json_int_t)steering_ack);
                if (result && child->model_handover)
                    json_object_set(result,"model_switch",child->model_handover);
                char *wire = result ? json_dumps(result,JSON_COMPACT) : NULL;
                n = runtime_reply(wire != NULL,wire ? wire : "cannot encode child result",out,cap);
                if (wire && n && RUNTIME_OP("collect")) { *slot = child->next; runtime_free(child); }
                free(wire); json_decref(result);
            }
        } else n = runtime_reply(false,"unknown child runtime operation",out,cap);
        json_decref(steer);
    }
    free(raw);
    return n;
#undef RUNTIME_OP
}
