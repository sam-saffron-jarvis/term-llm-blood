/* Included only by the installed chat-memory host. No generic execution API. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>

#define CHAT_MEMORY_INPUT_CAP (64u * 1024u)
#define CHAT_MEMORY_OUTPUT_CAP (256u * 1024u)
#define CHAT_MEMORY_DIR_FLAGS (O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)

static bool chat_memory_runner_component(const char *s) {
    return s && *s && strlen(s) <= NAME_MAX && !strchr(s, '/') &&
           strcmp(s, ".") && strcmp(s, "..");
}

/* Match the registry's directory trust, including sticky system ancestors
 * (e.g. /tmp) but never a shared writable registry, bundle or scripts dir. */
static bool chat_memory_runner_dir(int fd, uid_t uid, bool final) {
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISDIR(st.st_mode) &&
           (st.st_uid == uid || (!final && st.st_uid == 0)) &&
           (!(st.st_mode & (S_IWGRP | S_IWOTH)) ||
            (!final && st.st_uid == 0 && (st.st_mode & S_ISVTX)));
}

static int chat_memory_runner_root(const char *root, uid_t uid) {
    char path[PATH_MAX];
    if (!root || *root != '/' || !root[1] || strlen(root) >= sizeof path) return -1;
    strcpy(path, root);
    int fd = open("/", CHAT_MEMORY_DIR_FLAGS);
    char *save = NULL;
    for (char *part = strtok_r(path, "/", &save); fd >= 0 && part;
         part = strtok_r(NULL, "/", &save)) {
        if (!strcmp(part, ".")) continue;
        int next = chat_memory_runner_component(part) && chat_memory_runner_dir(fd, uid, false)
                 ? openat(fd, part, CHAT_MEMORY_DIR_FLAGS) : -1;
        close(fd);
        fd = next;
    }
    if (fd < 0 || chat_memory_runner_dir(fd, uid, true)) return fd;
    close(fd);
    return -1;
}

static bool chat_memory_runner_regular(int fd, uid_t uid, bool script) {
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_uid == uid &&
           (!script || st.st_nlink == 1) &&
           !(st.st_mode & (S_IWGRP | S_IWOTH | S_ISUID | S_ISGID));
}

/* /usr/bin/python3 may be a distribution-provided symlink. Neither the model
 * nor the caller's PATH controls this executable. Verify and execute its fd. */
static int chat_memory_runner_python(void) {
    int fd = open("/usr/bin/python3", O_PATH | O_CLOEXEC);
    if (fd < 0 || chat_memory_runner_regular(fd, 0, false)) return fd;
    close(fd);
    return -1;
}

/* Python's isolated mode drops ambient import paths; -S also drops .pth
 * startup code. Supply only checked source modules directly beside the fixed
 * script. They are read through the pinned scripts directory, not a CWD or
 * pathname that can be replaced. The main file's fd is already checked. */
#ifdef __APPLE__
/* One nonblocking open serves both the checks and the read. */
#define CHAT_MEMORY_OPEN_FLAGS "os.O_RDONLY|os.O_NONBLOCK"
#define CHAT_MEMORY_REOPEN "os.dup(fd)"
#else
#define CHAT_MEMORY_OPEN_FLAGS "os.O_PATH"
#define CHAT_MEMORY_REOPEN "'/proc/self/fd/'+str(fd)"
#endif
static const char chat_memory_runner_boot[] =
    "import importlib.util, os, stat, sys\n"
    "def _start():\n"
    "    path = sys.argv[1]\n"
    "    os.set_inheritable(4, False)\n"
    "    class Sibling:\n"
    "        def find_spec(self, full, search=None, target=None):\n"
    "            if search is not None or not full.isidentifier(): return None\n"
    "            try: os.stat(full+'.py', dir_fd=4, follow_symlinks=False)\n"
    "            except FileNotFoundError: return None\n"
    "            return importlib.util.spec_from_loader(full, self)\n"
    "        def create_module(self, spec): return None\n"
    "        def exec_module(self, module):\n"
    "            name = module.__name__+'.py'\n"
    "            src = os.path.join(os.path.dirname(path), name)\n"
    "            fd = os.open(name, " CHAT_MEMORY_OPEN_FLAGS "|os.O_NOFOLLOW|os.O_CLOEXEC, dir_fd=4)\n"
    "            try:\n"
    "                st = os.fstat(fd)\n"
    "                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1 or st.st_mode & 0o6022:\n"
    "                    raise ImportError('Unsafe memory helper')\n"
    "                with open(" CHAT_MEMORY_REOPEN ", 'rb') as stream:\n"
    "                    code = compile(stream.read(), src, 'exec', dont_inherit=True)\n"
    "            finally: os.close(fd)\n"
    "            module.__file__ = src\n"
    "            exec(code, vars(module))\n"
    "    sys.meta_path.insert(0, Sibling())\n"
    "    sys.argv[:] = [path]\n"
    "    with os.fdopen(3, 'rb') as stream:\n"
    "        code = compile(stream.read(), path, 'exec', dont_inherit=True)\n"
    "    main = vars(sys.modules['__main__'])\n"
    "    main['__file__'] = path\n"
    "    exec(code, main)\n"
    "_start()\n";

static void chat_memory_runner_close(int *fd) {
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

/* Keep every source descriptor clear of all child dup destinations. */
static bool chat_memory_runner_raise(int *fd) {
    if (*fd < 0) return false;
    if (*fd >= 6) return true;
    int copy = fcntl(*fd, F_DUPFD_CLOEXEC, 6);
    if (copy < 0) return false;
    close(*fd);
    *fd = copy;
    return true;
}

static bool chat_memory_runner_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

static int64_t chat_memory_runner_clock(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void chat_memory_runner_child(pid_t parent, int input, int output, int quiet,
                             int script, int scripts, int python,
                             char *const argv[], char *const env[]) {
    struct sigaction reset = {.sa_handler = SIG_DFL};
    sigemptyset(&reset.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig)
        if (sig != SIGKILL && sig != SIGSTOP) (void)sigaction(sig, &reset, NULL);
    if (prctl(PR_SET_PDEATHSIG, SIGKILL, 0L, 0L, 0L) < 0 || getppid() != parent ||
        setsid() < 0 || chdir("/") < 0 || dup2(input, 0) < 0 || dup2(output, 1) < 0 ||
        dup2(quiet, 2) < 0 || dup2(script, 3) < 0 || dup2(scripts, 4) < 0 ||
        dup3(python, 5, O_CLOEXEC) < 0 || close_range(6, UINT_MAX, 0) < 0 ||
        sigprocmask(SIG_SETMASK, &reset.sa_mask, NULL) < 0) _exit(127);
    fexecve(5, argv, env);
    _exit(127);
}

static char *chat_memory_runner_call(const char *root, const char *key, const char *name,
                            json_t *args, const char **err) {
    const bool recall = name && !strcmp(name, "memory_recall");
    const char *leaf = recall ? "memory_recall.py"
                     : name && !strcmp(name, "memory_inspect") ? "memory_inspect.py" : NULL;
    const char *home = getenv("HOME"), *xdg = getenv("XDG_CONFIG_HOME");
    char registry[PATH_MAX], path[PATH_MAX];
    *err = "Memory tool script is unavailable or unsafe";
    if (!leaf || !chat_memory_runner_component(key) || !root || !home || home[0] != '/' ||
        !home[1] || strlen(home) >= PATH_MAX || !json_is_object(args)) return NULL;
    int n = xdg && xdg[0] == '/'
          ? snprintf(registry, sizeof registry, "%s/term-llm/agents", xdg)
          : snprintf(registry, sizeof registry, "%s/.config/term-llm/agents", home);
    if (n < 0 || (size_t)n >= sizeof registry || strcmp(root, registry)) return NULL;
    n = snprintf(path, sizeof path, "%s/%s/scripts/%s", root, key, leaf);
    if (n < 0 || (size_t)n >= sizeof path) return NULL;

    uid_t uid = geteuid();
    int directory = chat_memory_runner_root(root, uid), bundle = -1, scripts = -1, inode = -1;
    int script = -1, python = -1, quiet = -1, in[2] = {-1,-1}, out[2] = {-1,-1};
    char *home_env = NULL, *key_env = NULL, *input = NULL, *text = NULL, *result = NULL;
    bool exited = false;
    pid_t child = -1;
    if (directory < 0 ||
        (bundle = openat(directory, key, CHAT_MEMORY_DIR_FLAGS)) < 0 || !chat_memory_runner_dir(bundle, uid, true) ||
        (scripts = openat(bundle, "scripts", CHAT_MEMORY_DIR_FLAGS)) < 0 || !chat_memory_runner_dir(scripts, uid, true) ||
        (inode = openat(scripts, leaf, O_PATH | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC)) < 0 ||
        !chat_memory_runner_regular(inode, uid, true)) goto done;
#ifdef __APPLE__
    script = term_mac_reopen(inode, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
#else
    char proc[64];
    snprintf(proc, sizeof proc, "/proc/self/fd/%d", inode);
    script = open(proc, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
#endif
    if (script < 0 || !chat_memory_runner_regular(script, uid, true)) goto done;
    chat_memory_runner_close(&directory);
    chat_memory_runner_close(&bundle);
    chat_memory_runner_close(&inode);

    *err = "Memory tool could not start";
    python = chat_memory_runner_python();
    quiet = open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW | O_NOCTTY);
    input = json_dumps(args, JSON_COMPACT);
    text = malloc(CHAT_MEMORY_OUTPUT_CAP + 1u);
    if (python < 0 || quiet < 0 || !input || !text ||
        asprintf(&home_env, "HOME=%s", home) < 0 || asprintf(&key_env, "MEMORY_AGENT=%s", key) < 0)
        goto done;
    char *const argv[] = {"/usr/bin/python3", "-I", "-B", "-S", "-X", "utf8", "-c",
                          (char *)chat_memory_runner_boot, path, NULL};
    char *const env[] = {home_env, key_env, "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", NULL};
    size_t input_len = strlen(input), sent = 0, size = 0;
    if (input_len > CHAT_MEMORY_INPUT_CAP) {
        *err = "Memory tool arguments exceed byte limit";
        goto done;
    }
    if (!chat_memory_runner_raise(&script) || !chat_memory_runner_raise(&scripts) ||
        !chat_memory_runner_raise(&python) || !chat_memory_runner_raise(&quiet) ||
        socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, in) < 0 ||
        !chat_memory_runner_raise(&in[0]) || shutdown(in[0], SHUT_WR) < 0 ||
        shutdown(in[1], SHUT_RD) < 0 || !chat_memory_runner_nonblocking(in[1]) ||
        pipe2(out, O_CLOEXEC) < 0 || !chat_memory_runner_raise(&out[1]) ||
        !chat_memory_runner_nonblocking(out[0])) goto done;

    int64_t start = chat_memory_runner_clock();
    if (start < 0) goto done;
    int64_t deadline = start + (recall ? 45000 : 15000);
    sigset_t all, previous;
    sigfillset(&all);
    if (pthread_sigmask(SIG_SETMASK, &all, &previous)) goto done;
    pid_t parent = getpid();
    child = fork();
    if (!child) chat_memory_runner_child(parent, in[0], out[1], quiet, script, scripts, python, argv, env);
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (child < 0) goto done;
    chat_memory_runner_close(&in[0]);
    chat_memory_runner_close(&out[1]);
    chat_memory_runner_close(&quiet);
    chat_memory_runner_close(&python);
    chat_memory_runner_close(&script);
    chat_memory_runner_close(&scripts);

    *err = "Memory tool returned no valid result";
    while (!exited || out[0] >= 0) {
        if (!exited) {
            siginfo_t info = {0};
            if (waitid(P_PID, (id_t)child, &info, WEXITED | WNOWAIT | WNOHANG) < 0) {
                if (errno == ECHILD) child = -1;
                if (errno != EINTR) goto done;
            } else if ((exited = info.si_pid != 0)) {
                // Kill any remaining helpers before allowing the leader PID to be reused.
                (void)kill(-child, SIGKILL);
                chat_memory_runner_close(&in[1]);
            }
        }
        if (exited && out[0] < 0) break;
        int64_t now = chat_memory_runner_clock();
        if (now < 0) goto done;
        if (now >= deadline) {
            *err = "Memory tool timed out";
            goto done;
        }
        struct pollfd polls[] = {{out[0], POLLIN, 0}, {in[1], POLLOUT, 0}};
        int delay = deadline - now < 50 ? (int)(deadline - now) : 50;
        if (poll(polls, 2, delay) < 0) {
            if (errno == EINTR) continue;
            goto done;
        }
        if (polls[0].revents) {
            size_t room = CHAT_MEMORY_OUTPUT_CAP + 1u - size;
            ssize_t got = read(out[0], text + size, room < 8192 ? room : 8192);
            if (got > 0) {
                size += (size_t)got;
                if (size > CHAT_MEMORY_OUTPUT_CAP) {
                    *err = "Memory tool output exceeds byte limit";
                    goto done;
                }
            } else if (!got) chat_memory_runner_close(&out[0]);
            else if (errno != EINTR && errno != EAGAIN) goto done;
        }
        if (polls[1].revents) {
            ssize_t wrote = send(in[1], input + sent, input_len - sent, MSG_NOSIGNAL);
            if (wrote > 0) {
                sent += (size_t)wrote;
                if (sent == input_len) chat_memory_runner_close(&in[1]);
            } else if (!wrote || errno == EPIPE || errno == ECONNRESET) chat_memory_runner_close(&in[1]);
            else if (errno != EINTR && errno != EAGAIN) goto done;
        }
    }
    int status;
    pid_t reaped;
    do { reaped = waitpid(child, &status, 0); } while (reaped < 0 && errno == EINTR);
    child = -1;
    if (reaped < 0 || !WIFEXITED(status) || WEXITSTATUS(status) != 0 ||
        sent != input_len || memchr(text, '\0', size)) goto done;
    json_t *output = json_loadb(text, size, JSON_REJECT_DUPLICATES, NULL);
    if (json_is_object(output) && json_is_true(json_object_get(output, "ok"))) {
        text[size] = '\0';
        result = text;
        text = NULL;
        *err = NULL;
    }
    json_decref(output);

done:
    if (child > 0) {
        if (!exited) {
            (void)kill(child, SIGKILL); // Also covers setup before setsid().
            (void)kill(-child, SIGKILL);
        }
        while (waitpid(child, NULL, 0) < 0 && errno == EINTR) {}
    }
    chat_memory_runner_close(&out[0]); chat_memory_runner_close(&out[1]);
    chat_memory_runner_close(&in[0]); chat_memory_runner_close(&in[1]);
    chat_memory_runner_close(&quiet); chat_memory_runner_close(&python); chat_memory_runner_close(&script);
    chat_memory_runner_close(&inode); chat_memory_runner_close(&scripts);
    chat_memory_runner_close(&bundle); chat_memory_runner_close(&directory);
    free(text); free(input); free(home_env); free(key_env);
    return result;
}
