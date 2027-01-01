#define _GNU_SOURCE
#include "macos/compat.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int private_dir(int fd) {
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISDIR(st.st_mode) && (st.st_mode & 07777) == 0700 &&
           st.st_uid == geteuid();
}

static int only_git(int fd) {
    struct stat st;
    if (fstatat(fd, ".git", &st, AT_SYMLINK_NOFOLLOW) < 0 || !S_ISDIR(st.st_mode) ||
        st.st_uid != geteuid())
        return 0;
    int scan = openat(fd, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (scan < 0)
        return 0;
    DIR *entries = fdopendir(scan);
    if (!entries) {
        close(scan);
        return 0;
    }
    int found = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(entries);
        if (!entry) {
            if (errno)
                found = 0;
            break;
        }
        const char *name = entry->d_name;
        if (!strcmp(name, ".") || !strcmp(name, ".."))
            continue;
        if (found || strcmp(name, ".git")) {
            found = 0;
            break;
        }
        found = 1;
    }
    closedir(entries);
    return found;
}

static long long monotonic_ms(void) {
    struct timespec now;
    return clock_gettime(CLOCK_MONOTONIC, &now) == 0 ? now.tv_sec * 1000LL + now.tv_nsec / 1000000 : -1;
}

static int wait_git(pid_t pid) {
    const long long start = monotonic_ms();
    struct pollfd p = {.fd = (int)syscall(SYS_pidfd_open, pid, 0), .events = POLLIN};
    int ready = 0, status;
    if (p.fd >= 0 && start >= 0) {
        for (;;) {
            long long now = monotonic_ms();
            if (now < 0 || now - start >= 10000)
                break;
            int r = poll(&p, 1, (int)(10000 - (now - start)));
            if (r < 0 && errno == EINTR)
                continue;
            ready = r > 0 && (p.revents & POLLIN);
            break;
        }
    }
    if (p.fd >= 0)
        close(p.fd);
    // Only signal a child that remains ours to reap, including on pidfd failure.
    pid_t got;
    do {
        got = waitpid(pid, &status, WNOHANG);
    } while (got < 0 && errno == EINTR);
    if (got == 0) {
        kill(pid, SIGKILL);
        do {
            got = waitpid(pid, &status, 0);
        } while (got < 0 && errno == EINTR);
    }
    return ready && got == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

#ifdef __APPLE__
/* /usr/bin/git is an xcrun shim: it writes a lookup cache larger than the file
 * limit below. Use the developer directory it would have selected. */
static const char *git_binary(void) {
    static const char selected[] = "/var/db/xcode_select_link/usr/bin/git";
    return !access(selected, X_OK) ? selected : "/Library/Developer/CommandLineTools/usr/bin/git";
}
#else
static const char *git_binary(void) {
    return "/usr/bin/git";
}
#endif

static int run_git(int dir, int quiet, int output, char *const argv[]) {
    char *const env[] = {
        "PATH=/usr/bin:/bin",
        "HOME=/dev/null",
        "LC_ALL=C",
        "GIT_CONFIG_NOSYSTEM=1",
        "GIT_CONFIG_SYSTEM=/dev/null",
        "GIT_CONFIG_GLOBAL=/dev/null",
        "GIT_TERMINAL_PROMPT=0",
        NULL,
    };
    const struct rlimit file_limit = {PATH_MAX, PATH_MAX}, no_core = {0, 0};
    struct sigaction child;
    if (sigaction(SIGCHLD, NULL, &child) < 0 || child.sa_handler != SIG_DFL ||
        (child.sa_flags & SA_NOCLDWAIT))
        return 0;
    pid_t pid = fork();
    if (pid == 0) {
        umask(077);
        if (fchdir(dir) < 0 || dup2(quiet, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
            dup2(quiet, STDERR_FILENO) < 0 || close_range(3, UINT_MAX, 0) < 0 ||
            setrlimit(RLIMIT_FSIZE, &file_limit) < 0 || setrlimit(RLIMIT_CORE, &no_core) < 0)
            _exit(126);
        execve(argv[0], argv, env);
        _exit(127);
    }
    return pid > 0 && wait_git(pid);
}

static int above_stdio(int fd) {
    if (fd < 0 || fd > STDERR_FILENO)
        return fd;
    int high = fcntl(fd, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    close(fd);
    return high;
}

static int git_top_matches(int fd, const char *expected) {
    struct stat st;
    char output[PATH_MAX];
    size_t len = strlen(expected);
    if (len >= sizeof(output) || fstat(fd, &st) < 0 || st.st_size != (off_t)(len + 1))
        return 0;
    for (size_t pos = 0; pos <= len;) {
        ssize_t n = pread(fd, output + pos, len + 1 - pos, (off_t)pos);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return 0;
        pos += (size_t)n;
    }
    return output[len] == '\n' && !memcmp(output, expected, len);
}

// The caller owns the fresh private root and removes it even on failure.
// agy walks ancestors from an empty cwd; it needs a real Git worktree boundary.
int acp_neutral(const char *root) {
    if (!root || root[0] != '/' || root[strlen(root) - 1] == '/')
        return 0;
    int base = open(root, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (base < 0)
        return 0;
    int ok = 0, dir = -1, quiet = -1, output = -1;
    char path[PATH_MAX];
    if (!private_dir(base) || !realpath(root, path) ||
        strlen(path) + sizeof("/neutral") > sizeof(path) || mkdirat(base, "neutral", 0700) < 0)
        goto done;
    strcat(path, "/neutral");
    dir = openat(base, "neutral", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (!private_dir(dir))
        goto done;
    quiet = above_stdio(open("/dev/null", O_RDWR | O_CLOEXEC));
    output = above_stdio(memfd_create("agy-neutral", MFD_CLOEXEC));
    if (quiet < 0 || output < 0)
        goto done;
    char *git = (char *)git_binary();
    char *const init[] = {git, "init", "-q", "--template=", NULL};
    char *const top[] = {git, "rev-parse", "--show-toplevel", NULL};
    struct stat opened, current;
    ok = run_git(dir, quiet, quiet, init) && only_git(dir) && run_git(dir, quiet, output, top) &&
         git_top_matches(output, path) && only_git(dir) && fstat(dir, &opened) == 0 &&
         lstat(path, &current) == 0 && S_ISDIR(current.st_mode) && opened.st_dev == current.st_dev &&
         opened.st_ino == current.st_ino;
done:
    if (output >= 0)
        close(output);
    if (quiet >= 0)
        close(quiet);
    if (dir >= 0)
        close(dir);
    close(base);
    return ok;
}
