#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/agents/profile/script_runner.h"
#include "internal/codemode/code.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <openssl/evp.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define INSTALLED_PROFILE_DIR (O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
#define INSTALLED_PROFILE_FILE_CAP (1024u * 1024u)
#define INSTALLED_PROFILE_SOURCES_CAP (4u * 1024u * 1024u)
#define INSTALLED_PROFILE_OUTPUT_CAP (64u * 1024u)
#define INSTALLED_PROFILE_SIBLING_CAP 64u
#define INSTALLED_PROFILE_ENTRIES_CAP 512u
#define INSTALLED_PROFILE_ENV_MAX 16u
#define INSTALLED_PROFILE_FD_MIN 5

struct ProfileScriptRunner {
    int bundle, sources, python, timeout;
    bool used;
    char *root, *key, *script, *path;
    char identity[65];
    struct stat main_stat;
    char *env[INSTALLED_PROFILE_ENV_MAX + 7]; /* six fixed entries, literals, NULL */
};

static bool alpha(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool digit(unsigned char c) { return c >= '0' && c <= '9'; }

static bool component(const char *p, size_t n) {
    if (!n || n > NAME_MAX || p[0] == '.') return false;
    for (size_t i = 0; i < n; ++i)
        if (!alpha(p[i]) && !digit(p[i]) && !strchr("_.-", p[i])) return false;
    return true;
}

static bool identifier(const char *p, size_t n) {
    if (!n || (!alpha(*p) && *p != '_')) return false;
    for (size_t i = 1; i < n; ++i)
        if (!alpha(p[i]) && !digit(p[i]) && p[i] != '_') return false;
    return true;
}

static bool python_file(const char *name, size_t n) {
    return n > 3 && !memcmp(name + n - 3, ".py", 3);
}

static bool reserved_env(const char *name) {
    const char *const exact[] = {"HOME", "PATH", "LANG", "LANGUAGE", "PWD", "OLDPWD",
        "SHELL", "ENV", "BASH_ENV", "IFS", "CDPATH", "GCONV_PATH", "LOCPATH",
        "TMPDIR", "TMP", "TEMP", "RES_OPTIONS", "HOSTALIASES"};
    const char *const prefixes[] = {"LD_", "DYLD_", "GLIBC_", "LC_", "PYTHON", "XDG_", "TERM_LLM_"};
    for (size_t i = 0; i < sizeof exact / sizeof *exact; ++i)
        if (!strcasecmp(name, exact[i])) return true;
    for (size_t i = 0; i < sizeof prefixes / sizeof *prefixes; ++i)
        if (!strncasecmp(name, prefixes[i], strlen(prefixes[i]))) return true;
    return false;
}

bool profile_script_decl_valid(const char *key, const char *tool_name,
                                  const char *script, const json_t *env,
                                  int timeout_seconds) {
    if (!key || !component(key, strlen(key)) || !tool_name || strlen(tool_name) > 64 ||
        *tool_name < 'a' || *tool_name > 'z' || !identifier(tool_name, strlen(tool_name)) ||
        !script || strlen(script) >= PATH_MAX || !json_is_object(env) ||
        json_object_size(env) > INSTALLED_PROFILE_ENV_MAX || timeout_seconds < 1 ||
        timeout_seconds > PROFILE_RUNNER_TIMEOUT_MAX) return false;
    for (const char *p = script, *end; ; p = end + 1) {
        end = strchr(p, '/');
        const size_t n = end ? (size_t)(end - p) : strlen(p);
        if (!component(p, n) || (!end && !python_file(p, n))) return false;
        if (!end) break;
    }
    const char *var;
    json_t *entry;
    json_object_foreach((json_t *)env, var, entry) {
        const char *value = json_string_value(entry);
        size_t n = json_string_length(entry);
        if (strlen(var) > 64 || !identifier(var, strlen(var)) || reserved_env(var) ||
            !value || n > 4096 || strlen(value) != n ||
            (!strcasecmp(var, "MEMORY_AGENT") && (strcmp(var, "MEMORY_AGENT") || strcmp(key, value))))
            return false;
    }
    return true;
}

static bool dir_ok(int fd, uid_t uid, bool ancestor) {
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISDIR(st.st_mode) &&
           (st.st_uid == uid || (ancestor && st.st_uid == 0)) &&
           (!(st.st_mode & (S_IWGRP | S_IWOTH)) ||
            (ancestor && st.st_uid == 0 && (st.st_mode & S_ISVTX)));
}

/* As for memory tools, sticky root-owned system ancestors may anchor private homes;
 * all registry/bundle components must be private to the current user. */
static int open_root(const char *root, uid_t uid) {
    char path[PATH_MAX];
    if (!root || *root != '/' || !root[1] || strlen(root) >= sizeof path) return -1;
    strcpy(path, root);
    int fd = open("/", INSTALLED_PROFILE_DIR);
    char *save = NULL;
    for (char *part = strtok_r(path, "/", &save); fd >= 0 && part;
         part = strtok_r(NULL, "/", &save)) {
        if (!strcmp(part, ".")) continue;
        int next = strcmp(part, "..") && dir_ok(fd, uid, true)
                 ? openat(fd, part, INSTALLED_PROFILE_DIR) : -1;
        close(fd);
        fd = next;
    }
    if (fd < 0 || dir_ok(fd, uid, false)) return fd;
    close(fd);
    return -1;
}

static int open_subdir(int dir, const char *part, uid_t uid) {
    int fd = openat(dir, part, INSTALLED_PROFILE_DIR);
    if (fd < 0 || dir_ok(fd, uid, false)) return fd;
    close(fd);
    return -1;
}

static bool regular(const struct stat *st, uid_t uid, bool source) {
    return S_ISREG(st->st_mode) && st->st_uid == uid && (!source || st->st_nlink == 1) &&
           !(st->st_mode & (S_IWGRP | S_IWOTH | S_ISUID | S_ISGID));
}

static bool same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

static bool unchanged(const struct stat *a, const struct stat *b) {
    return same_inode(a, b) && a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static bool stopped(void) {
    sigset_t pending;
    return cm_local_stop() || sigpending(&pending) != 0 || sigismember(&pending, SIGINT) == 1 ||
           sigismember(&pending, SIGTERM) == 1 || sigismember(&pending, SIGHUP) == 1 ||
           sigismember(&pending, SIGQUIT) == 1;
}

static bool write_all(int fd, const void *bytes, size_t n) {
    const char *p = bytes;
    while (n) {
        if (stopped()) return false;
        ssize_t wrote = write(fd, p, n);
        if (wrote < 0 && errno == EINTR) continue;
        if (wrote <= 0) return false;
        p += wrote;
        n -= (size_t)wrote;
    }
    return true;
}

/* Snapshot format: module name (blank for main) + newline, then exactly
 * eight hex length digits and that many source bytes. Digest and seal the
 * same bytes that Python will compile, not a pathname or a mutable fd. */
static bool copy_source(int dir, const char *leaf, size_t module_len, uid_t uid,
                        int dest, EVP_MD_CTX *hash, size_t *total, struct stat *main_stat) {
    if (stopped()) return false;
    int inode = openat(dir, leaf, O_PATH | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC), fd = -1;
    struct stat before, after;
    bool ok = false;
    if (inode < 0) return false;
    if (fstat(inode, &before) < 0 || !regular(&before, uid, true) || before.st_size < 0 ||
        (uintmax_t)before.st_size > INSTALLED_PROFILE_FILE_CAP) goto done;
    const size_t n = (size_t)before.st_size;
    if (n + module_len + 9 > INSTALLED_PROFILE_SOURCES_CAP - *total) goto done;
    char header[NAME_MAX + 10], buf[8192];
#ifdef __APPLE__
    fd = term_mac_reopen(inode, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
#else
    char proc[64];
    snprintf(proc, sizeof proc, "/proc/self/fd/%d", inode);
    fd = open(proc, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
#endif
    if (fd < 0) goto done;
    int bytes = snprintf(header, sizeof header, "%.*s\n%08zx", (int)module_len, leaf, n);
    if (bytes != (int)(module_len + 9) || !write_all(dest, header, (size_t)bytes) ||
        EVP_DigestUpdate(hash, header, (size_t)bytes) != 1) goto done;
    size_t copied = 0;
    while (copied < n) {
        if (stopped()) goto done;
        size_t chunk = n - copied < sizeof buf ? n - copied : sizeof buf;
        ssize_t got = read(fd, buf, chunk);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0 || !write_all(dest, buf, (size_t)got) ||
            EVP_DigestUpdate(hash, buf, (size_t)got) != 1) goto done;
        copied += (size_t)got;
    }
    if (fstat(fd, &after) < 0 || !regular(&after, uid, true) || !unchanged(&before, &after)) goto done;
    *total += n + (size_t)bytes;
    if (main_stat) *main_stat = after;
    ok = true;
done:
    if (fd >= 0) close(fd);
    close(inode);
    return ok;
}

static int sort_names(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

static bool copy_siblings(int dir, const char *leaf, uid_t uid, int dest,
                          EVP_MD_CTX *hash, size_t *total) {
    int list = openat(dir, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (list < 0) return false;
    DIR *dp = fdopendir(list);
    if (!dp) { close(list); return false; }
    char *names[INSTALLED_PROFILE_SIBLING_CAP];
    size_t count = 0, entries = 0;
    bool ok = false;
    for (;;) {
        if (stopped()) goto done;
        errno = 0;
        struct dirent *entry = readdir(dp);
        if (!entry) { if (errno) goto done; break; }
        if (++entries > INSTALLED_PROFILE_ENTRIES_CAP) goto done;
        const char *name = entry->d_name;
        size_t n = strlen(name);
        if (!python_file(name, n) || !identifier(name, n - 3) || !strcmp(name, leaf)) continue;
        if (count == INSTALLED_PROFILE_SIBLING_CAP || !(names[count] = strdup(name))) goto done;
        ++count;
    }
    qsort(names, count, sizeof names[0], sort_names);
    for (size_t i = 0; i < count; ++i)
        if (!copy_source(dir, names[i], strlen(names[i]) - 3, uid, dest, hash, total, NULL)) goto done;
    ok = true;
done:
    for (size_t i = 0; i < count; ++i) free(names[i]);
    closedir(dp);
    return ok;
}

static void close_fd(int *fd) {
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static bool snapshot(const char *root, const char *key, const char *script,
                     int *bundle, int *sources, struct stat *main_stat, char identity[65]) {
    char path[PATH_MAX];
    strcpy(path, script); /* callers have checked script size/components */
    uid_t uid = geteuid();
    int registry = open_root(root, uid), base = -1, dir = -1, dest = -1;
    EVP_MD_CTX *hash = NULL;
    bool ok = false;
    if (registry < 0 || (base = open_subdir(registry, key, uid)) < 0 ||
        (dir = fcntl(base, F_DUPFD_CLOEXEC, INSTALLED_PROFILE_FD_MIN)) < 0) goto done;
    char *leaf = path;
    for (char *slash; (slash = strchr(leaf, '/')); leaf = slash + 1) {
        *slash = '\0';
        int next = open_subdir(dir, leaf, uid);
        close(dir);
        dir = next;
        if (dir < 0) goto done;
    }
    size_t total = 0;
    unsigned char digest[32];
    unsigned int n;
    dest = memfd_create("b4a-approved-python", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    hash = EVP_MD_CTX_new();
    if (dest < 0 || !hash || EVP_DigestInit_ex(hash, EVP_sha256(), NULL) != 1 ||
        !copy_source(dir, leaf, 0, uid, dest, hash, &total, main_stat) ||
        !copy_siblings(dir, leaf, uid, dest, hash, &total) ||
        EVP_DigestFinal_ex(hash, digest, &n) != 1 || n != sizeof digest ||
        fcntl(dest, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL) < 0 ||
        lseek(dest, 0, SEEK_SET) != 0) goto done;
    for (unsigned int i = 0; i < n; ++i) snprintf(identity + 2 * i, 3, "%02x", digest[i]);
    *bundle = base;
    *sources = dest;
    base = dest = -1;
    ok = true;
done:
    EVP_MD_CTX_free(hash);
    close_fd(&dest);
    close_fd(&dir);
    close_fd(&base);
    close_fd(&registry);
    return ok;
}

void profile_runner_free(ProfileScriptRunner *r) {
    if (!r) return;
    close_fd(&r->bundle);
    close_fd(&r->sources);
    close_fd(&r->python);
    free(r->root); free(r->key); free(r->script); free(r->path);
    for (size_t i = 0; i < sizeof r->env / sizeof r->env[0]; ++i) free(r->env[i]);
    free(r);
}

static bool env_add(ProfileScriptRunner *r, size_t index, const char *name, const char *value) {
    char *entry;
    if (asprintf(&entry, "%s=%s", name, value) < 0) return false;
    r->env[index] = entry;
    return true;
}

ProfileScriptRunner *profile_runner_pin(const char *root, const char *key, const char *tool_name,
                          const char *script, const json_t *env,
                          int timeout_seconds, const char **err) {
    *err = "Custom script is unavailable or unsafe";
    if (!root || !profile_script_decl_valid(key, tool_name, script, env, timeout_seconds)) return NULL;
    const char *home = getenv("HOME"), *xdg = getenv("XDG_CONFIG_HOME");
    if (!home || *home != '/' || !home[1] || strlen(home) >= PATH_MAX) return NULL;
    char config[PATH_MAX], expected[PATH_MAX], bundle[PATH_MAX], path[PATH_MAX];
    int n = xdg && xdg[0] == '/' ? snprintf(config, sizeof config, "%s", xdg)
                                : snprintf(config, sizeof config, "%s/.config", home);
    if (n < 0 || (size_t)n >= sizeof config) return NULL;
    n = snprintf(expected, sizeof expected, "%s/term-llm/agents", config);
    if (n < 0 || (size_t)n >= sizeof expected || strcmp(expected, root)) return NULL;
    n = snprintf(bundle, sizeof bundle, "%s/%s", root, key);
    if (n < 0 || (size_t)n >= sizeof bundle) return NULL;
    n = snprintf(path, sizeof path, "%s/%s", bundle, script);
    if (n < 0 || (size_t)n >= sizeof path) return NULL;

    ProfileScriptRunner *r = calloc(1, sizeof *r);
    if (!r) return NULL;
    r->bundle = r->sources = r->python = -1;
    r->timeout = timeout_seconds;
    r->root = strdup(root); r->key = strdup(key); r->script = strdup(script); r->path = strdup(path);
    if (!r->root || !r->key || !r->script || !r->path ||
        !env_add(r, 0, "HOME", home) || !env_add(r, 1, "XDG_CONFIG_HOME", config) ||
        !env_add(r, 2, "LANG", "C.UTF-8") || !env_add(r, 3, "PATH", "/usr/bin:/bin") ||
        !env_add(r, 4, "TERM_LLM_AGENT_DIR", bundle) || !env_add(r, 5, "TERM_LLM_TOOL_NAME", tool_name)) goto fail;
    const char *var;
    json_t *entry;
    size_t used = 6;
    json_object_foreach((json_t *)env, var, entry)
        if (!env_add(r, used++, var, json_string_value(entry))) goto fail;

    /* Pin the distro interpreter (it may itself be a root-owned symlink). */
    struct stat py;
    r->python = open("/usr/bin/python3", O_PATH | O_CLOEXEC);
    if (r->python < 0 || fstat(r->python, &py) < 0 || !regular(&py, 0, false) ||
        !snapshot(root, key, script, &r->bundle, &r->sources, &r->main_stat, r->identity)) goto fail;
    *err = NULL;
    return r;
fail:
    profile_runner_free(r);
    return NULL;
}

const char *profile_runner_identity(const ProfileScriptRunner *r) { return r ? r->identity : NULL; }

static bool still_installed(const ProfileScriptRunner *r) {
    int bundle = -1, sources = -1;
    char identity[65];
    struct stat main, old_dir, new_dir;
    bool ok = snapshot(r->root, r->key, r->script, &bundle, &sources, &main, identity) &&
              fstat(r->bundle, &old_dir) == 0 && fstat(bundle, &new_dir) == 0 &&
              same_inode(&old_dir, &new_dir) && unchanged(&r->main_stat, &main) &&
              !strcmp(r->identity, identity);
    close_fd(&bundle); close_fd(&sources);
    return ok;
}

/* Only the approved source pack is importable from the bundle. Python's
 * isolated/no-site flags exclude environment, home and workspace imports.
 * This is trusted program execution, not a syscall or filesystem sandbox. */
static const char boot[] =
    "import importlib.util, os, sys\n"
    "def _start():\n"
    "    path = sys.argv[1]\n"
    "    modules = {}\n"
    "    with os.fdopen(3, 'rb') as stream:\n"
    "        while (line := stream.readline()):\n"
    "            name = line[:-1].decode('ascii')\n"
    "            modules[name] = stream.read(int(stream.read(8), 16))\n"
    "    class Sibling:\n"
    "        def find_spec(self, full, search=None, target=None):\n"
    "            if search is None and full and full in modules:\n"
    "                return importlib.util.spec_from_loader(full, self)\n"
    "        def create_module(self, spec): return None\n"
    "        def exec_module(self, module):\n"
    "            name = module.__name__\n"
    "            source = os.path.join(os.path.dirname(path), name+'.py')\n"
    "            module.__file__ = source\n"
    "            exec(compile(modules[name], source, 'exec', dont_inherit=True), vars(module))\n"
    "    sys.meta_path.insert(0, Sibling())\n"
    "    sys.argv[:] = [path]\n"
    "    main = vars(sys.modules['__main__'])\n"
    "    main['__file__'] = path\n"
    "    exec(compile(modules.pop(''), path, 'exec', dont_inherit=True), main)\n"
    "_start()\n";

static bool raise_fd(int *fd) {
    if (*fd < 0) return false;
    if (*fd >= INSTALLED_PROFILE_FD_MIN) return true;
    int copy = fcntl(*fd, F_DUPFD_CLOEXEC, INSTALLED_PROFILE_FD_MIN);
    if (copy < 0) return false;
    close(*fd);
    *fd = copy;
    return true;
}

static bool nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

static int64_t millis(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void run_child(pid_t parent, const ProfileScriptRunner *r, int input, int output,
                      int quiet, char *const argv[]) {
    struct sigaction reset = {.sa_handler = SIG_DFL};
    sigemptyset(&reset.sa_mask);
    for (int sig = 1; sig < NSIG; ++sig)
        if (sig != SIGKILL && sig != SIGSTOP) (void)sigaction(sig, &reset, NULL);
    struct rlimit core = {0, 0};
    if (prctl(PR_SET_PDEATHSIG, SIGKILL, 0L, 0L, 0L) < 0 || getppid() != parent ||
        prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) < 0 || setrlimit(RLIMIT_CORE, &core) < 0 ||
        setsid() < 0 || fchdir(r->bundle) < 0 || dup2(input, 0) < 0 || dup2(output, 1) < 0 ||
        dup2(quiet, 2) < 0 || dup2(r->sources, 3) < 0 || dup3(r->python, 4, O_CLOEXEC) < 0 ||
        close_range(INSTALLED_PROFILE_FD_MIN, UINT_MAX, 0) < 0 ||
        sigprocmask(SIG_SETMASK, &reset.sa_mask, NULL) < 0) _exit(127);
    fexecve(4, argv, r->env);
    _exit(127);
}

char *profile_runner_call(ProfileScriptRunner *r, const char *exact_json, const char **err) {
    *err = "Custom script approval is missing or expired";
    if (!r || r->used || !exact_json) return NULL;
    r->used = true;
    size_t input_len = strnlen(exact_json, PROFILE_RUNNER_INPUT_MAX + 1u);
    if (!input_len || input_len > PROFILE_RUNNER_INPUT_MAX) {
        *err = "Custom script arguments exceed byte limit or are empty";
        return NULL;
    }
    json_t *args = json_loadb(exact_json, input_len, JSON_REJECT_DUPLICATES, NULL);
    bool valid = json_is_object(args);
    json_decref(args);
    if (!valid) { *err = "Invalid custom script arguments"; return NULL; }
    if (!still_installed(r)) {
        *err = stopped() ? "Custom script interrupted before execution" :
                           "Custom script changed or became unsafe after approval";
        return NULL;
    }
    if (stopped()) { *err = "Custom script interrupted before execution"; return NULL; }

    *err = "Custom script could not start";
    int quiet = open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW | O_NOCTTY);
    int in[2] = {-1,-1}, out[2] = {-1,-1};
    pid_t child = -1;
    bool exited = false;
    char *text = malloc(INSTALLED_PROFILE_OUTPUT_CAP + 1u), *result = NULL;
    size_t sent = 0, used = 0;
    if (!text || !raise_fd(&r->bundle) || !raise_fd(&r->sources) || !raise_fd(&r->python) ||
        !raise_fd(&quiet) || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, in) < 0 ||
        !raise_fd(&in[0]) || shutdown(in[0], SHUT_WR) < 0 || shutdown(in[1], SHUT_RD) < 0 ||
        !nonblocking(in[1]) || pipe2(out, O_CLOEXEC) < 0 || !raise_fd(&out[1]) || !nonblocking(out[0])) goto done;
    int64_t start = millis();
    if (start < 0) goto done;
    int64_t deadline = start + r->timeout * 1000LL;
    char *const argv[] = {"/usr/bin/python3", "-I", "-B", "-S", "-X", "utf8", "-c",
                          (char *)boot, r->path, NULL};
    sigset_t all, previous;
    sigfillset(&all);
    if (pthread_sigmask(SIG_SETMASK, &all, &previous)) goto done;
    pid_t parent = getpid();
    child = fork();
    if (!child) run_child(parent, r, in[0], out[1], quiet, argv);
    (void)pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (child < 0) goto done;
    close_fd(&in[0]); close_fd(&out[1]); close_fd(&quiet);

    *err = "Custom script result could not be collected";
    while (!exited || out[0] >= 0) {
        if (stopped()) { *err = "Custom script interrupted"; goto done; }
        if (!exited) {
            siginfo_t info = {0};
            if (waitid(P_PID, (id_t)child, &info, WEXITED | WNOWAIT | WNOHANG) < 0) {
                if (errno == ECHILD) child = -1;
                if (errno != EINTR) goto done;
            } else if (info.si_pid) {
                exited = true;
                /* Reap only after signaling the group; leader PID cannot yet be reused. */
                (void)kill(-child, SIGKILL);
                close_fd(&in[1]);
            }
        }
        if (exited && out[0] < 0) break;
        int64_t now = millis();
        if (now < 0) goto done;
        if (now >= deadline) { *err = "Custom script timed out"; goto done; }
        struct pollfd ready[] = {{out[0], POLLIN, 0}, {in[1], POLLOUT, 0}};
        int wait = deadline - now < 50 ? (int)(deadline - now) : 50;
        if (poll(ready, 2, wait) < 0) {
            if (errno == EINTR) continue;
            goto done;
        }
        if (ready[0].revents) {
            size_t room = INSTALLED_PROFILE_OUTPUT_CAP + 1u - used;
            ssize_t got = read(out[0], text + used, room < 8192 ? room : 8192);
            if (got > 0) {
                used += (size_t)got;
                if (used > INSTALLED_PROFILE_OUTPUT_CAP) { *err = "Custom script stdout exceeds byte limit"; goto done; }
            } else if (!got) close_fd(&out[0]);
            else if (errno != EINTR && errno != EAGAIN) goto done;
        }
        if (ready[1].revents) {
            ssize_t wrote = send(in[1], exact_json + sent, input_len - sent, MSG_NOSIGNAL);
            if (wrote > 0) {
                sent += (size_t)wrote;
                if (sent == input_len) close_fd(&in[1]);
            } else if (!wrote || errno == EPIPE || errno == ECONNRESET) close_fd(&in[1]);
            else if (errno != EINTR && errno != EAGAIN) goto done;
        }
    }
    int status;
    pid_t reaped;
    do { reaped = waitpid(child, &status, 0); } while (reaped < 0 && errno == EINTR);
    child = -1;
    if (reaped < 0) goto done;
    if (!WIFEXITED(status)) { *err = "Custom script terminated by signal"; goto done; }
    if (WEXITSTATUS(status)) { *err = "Custom script exited with nonzero status"; goto done; }
    if (sent != input_len) { *err = "Custom script did not receive complete arguments"; goto done; }
    if (memchr(text, '\0', used)) { *err = "Custom script stdout is not valid text"; goto done; }
    json_t *utf8 = json_stringn(text, used);
    if (!utf8) { *err = "Custom script stdout is not valid text"; goto done; }
    json_decref(utf8);
    text[used] = '\0';
    result = text;
    text = NULL;
    *err = NULL;

done:
    if (child > 0) {
        if (!exited) {
            /* Also covers the window before the child becomes group leader. */
            (void)kill(child, SIGKILL);
            (void)kill(-child, SIGKILL);
        }
        while (waitpid(child, NULL, 0) < 0 && errno == EINTR) {}
    }
    close_fd(&out[0]); close_fd(&out[1]); close_fd(&in[0]); close_fd(&in[1]); close_fd(&quiet);
    free(text);
    return result;
}
