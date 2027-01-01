#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/agentrun/steer.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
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

unsigned lt_workspace_readers(const char *csv)
{
    for (unsigned i = 1; csv && i < sizeof reader_csv / sizeof *reader_csv; ++i)
        if (!strcmp(csv, reader_csv[i])) return i;
    return 0;
}

unsigned lt_workspace_reader(const char *name)
{
    unsigned bit = lt_workspace_readers(name);
    return bit && (bit & (bit - 1)) == 0 ? bit : 0;
}

const char *lt_workspace_csv(unsigned readers)
{
    return readers < sizeof reader_csv / sizeof *reader_csv ? reader_csv[readers] : NULL;
}

const char *lt_child_tools(void)
{
    const char *csv = getenv(CHILD_READERS);
    return lt_workspace_readers(csv) ? csv : NULL;
}

bool lt_child_workspace_valid(void)
{
    const char *root = getenv(CHILD_ROOT);
    return root && lt_child_root_valid(CHILD_ROOT_FD, root);
}

int lt_child_mode(void)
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
    if (workspace ? !lt_child_tools() : readers != NULL) return -1;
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
const char *lt_child_base(const char *proposed)
{
    const char *base = getenv(CHILD_BASE), *proxy = getenv(CHILD_PROXY);
    if (!base || !proxy) return NULL;
    if (!*proxy) return strcmp(base, proposed) == 0 ? base : NULL;
    const char *opened = lt_img_root();
    return !*proposed && opened && !strcmp(opened, proxy) ? base : NULL;
}

bool lt_child_ready(bool readable)
{
    static bool reported;
    struct stat st;
    int flags;
    if (reported || (flags = fcntl(CHILD_READY_FD, F_GETFL)) < 0 ||
        (flags & (O_ACCMODE | O_PATH)) != O_WRONLY ||
        fstat(CHILD_READY_FD, &st) < 0 || !S_ISFIFO(st.st_mode)) return false;
    if (readable && !lt_child_root_valid(CHILD_ROOT_FD, getenv(CHILD_ROOT))) return false;
    if (!background_steer_child_attach()) return false;
    const char event = readable ? 'R' : 'N';
    ssize_t n;
    do { n = write(CHILD_READY_FD, &event, 1); } while (n < 0 && errno == EINTR);
    close(CHILD_READY_FD);
    reported = true;
    return n == 1;
}

void lt_child_progress(char event)
{
    int saved = errno;
    int mode = lt_child_mode();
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
    if (!lt_provider || !*lt_provider) {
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
    if ((workspace && (!delegated || !read_scope || !lt_workspace_csv(workspace))) ||
        (delegated && (!ordinary || (read_scope && !workspace) || strncmp(lt_provider, "chatgpt:", 8) ||
                       !lt_provider[8] || !lt_base || strncmp(lt_base, "chatgpt:/", 9) || !lt_proxy || !*lt_proxy))) {
        *err = "invalid delegated child launch";
        return -1;
    }
    if (ordinary && (!lt_config || !*lt_config)) {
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
                       (workspace && !lt_child_root_valid(rootfd, cwd)))) {
        *err = "invalid pinned child working directory";
        return -1;
    }
    char *dir = NULL;
    if (!read_scope && !background) {
        dir = lt_path(cwd && *cwd ? cwd : ".", false, false, err);
        if (!dir) return -1;
    }

    *err = ordinary ? "local child startup validation failed" : "cannot start child ask";
    char *agent_arg = NULL, *root_env = NULL, *base_env = NULL, *proxy_env = NULL, *readers_env = NULL, **env = NULL;
    int input = -1, nullfd = -1, pinned = -1, steer_copy = -1;
    int out[2] = {-1, -1}, ready[2] = {-1, -1}, progress[2] = {-1, -1};
    pid_t result = -1;
    if (ordinary && (!lt_base || !*lt_base || !lt_proxy ||
        !(agent_arg = child_value("--agent=", name)) ||
        !(base_env = child_value(CHILD_BASE "=", lt_base)) ||
        !(proxy_env = child_value(CHILD_PROXY "=", lt_proxy)))) goto done;
    if (read_scope && !(root_env = child_value(CHILD_ROOT "=", cwd))) goto done;
    if (workspace && !(readers_env = child_value(CHILD_READERS "=", lt_workspace_csv(workspace)))) goto done;
    env = child_env(ordinary ? (workspace ? CHILD_MARKER "=workspace" : read_scope ? CHILD_MARKER "=read" :
                               delegated ? CHILD_MARKER "=delegated" : CHILD_MARKER "=none") : NULL,
                    root_env, base_env, proxy_env, readers_env, background);
    if (!env) goto done;

    char *argv[13];
    size_t argc = 0;
    argv[argc++] = "term-llm";
    if (lt_config && *lt_config) {
        argv[argc++] = "--config";
        argv[argc++] = (char *)lt_config;
    }
    argv[argc++] = "ask";
    argv[argc++] = "--no-session";
    argv[argc++] = "--text";
    argv[argc++] = "--no-spinner";
    argv[argc++] = "--timeout=120s";
    argv[argc++] = "-p";
    argv[argc++] = (char *)(background ? selector : lt_provider);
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

pid_t lt_child(const char *prompt, const char *system, const char *cwd, int *outfd, const char **err)
{
    return child_launch(prompt, system, NULL, cwd, -1, false, 0, outfd, NULL, NULL, NULL, -1, NULL, err);
}

pid_t lt_child_agent(const char *prompt, const char *name, const char *cwd, int rootfd, bool delegated, unsigned workspace,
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
