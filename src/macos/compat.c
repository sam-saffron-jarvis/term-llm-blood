#include "compat.h"

#ifdef __APPLE__
#include <libproc.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <poll.h>
#include <stdio.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <sys/xattr.h>
#include "sys/prctl.h"

#undef socket
#undef socketpair
#undef shutdown
#undef execve

static void close_keep_errno(int fd) {
    int saved = errno;
    close(fd);
    errno = saved;
}

/* Paths and pinned inodes */

static char executable[PATH_MAX];

__attribute__((constructor)) static void find_executable(void) {
    char path[PATH_MAX];
    uint32_t size = sizeof path;
    if (_NSGetExecutablePath(path, &size) != 0 || !realpath(path, executable))
        executable[0] = '\0';
}

const char *term_mac_executable(void) { return executable; }

bool term_mac_root_alias(char *path, size_t capacity) {
    static const char *const names[] = {"/tmp", "/var", "/etc"};
    static const char prefix[] = "/private";
    for (size_t i = 0; i < sizeof names / sizeof *names; i++) {
        size_t n = strlen(names[i]), length = strlen(path);
        if (strncmp(path, names[i], n) || (path[n] && path[n] != '/'))
            continue;
        if (length + sizeof prefix > capacity)
            return false;
        memmove(path + sizeof prefix - 1, path, length + 1);
        memcpy(path, prefix, sizeof prefix - 1);
        break;
    }
    return true;
}

int term_mac_reopen(int fd, int flags) {
    struct stat pinned, opened;
    char path[64];
    if (fstat(fd, &pinned) < 0)
        return -1;
    /* volfs resolves an inode number, so a renamed or replaced name cannot
     * redirect this. The comparison also covers a recycled inode number. */
    snprintf(path, sizeof path, "/.vol/%d/%llu", pinned.st_dev, (unsigned long long)pinned.st_ino);
    int next = open(path, flags | O_NOFOLLOW);
    if (next < 0)
        return -1;
    if (fstat(next, &opened) < 0 || opened.st_dev != pinned.st_dev || opened.st_ino != pinned.st_ino ||
        opened.st_gen != pinned.st_gen) {
        close(next);
        errno = ESTALE;
        return -1;
    }
    return next;
}

int term_mac_openat2(int dir, const char *path, const struct open_how *how, size_t size) {
    const uint64_t known = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV;
    /* Every caller wants confinement without symlinks; support only that. */
    if (size != sizeof *how || (how->resolve & ~known) || !(how->resolve & RESOLVE_BENEATH) ||
        !(how->resolve & RESOLVE_NO_SYMLINKS)) {
        errno = EINVAL;
        return -1;
    }
    /* O_NOFOLLOW_ANY already covers the leaf, and the kernel rejects it in
     * combination with O_NOFOLLOW. O_NONBLOCK keeps a FIFO from blocking. */
    int flags = ((int)how->flags & ~O_NOFOLLOW) | O_NOFOLLOW_ANY | O_RESOLVE_BENEATH;
    if (flags & O_PATH) {
        flags |= O_NONBLOCK;
        /* As on Linux, this pair pins a final symlink itself. */
        if (how->flags & O_NOFOLLOW)
            flags |= O_SYMLINK;
    }
    int fd = openat(dir, path, flags, (mode_t)how->mode);
    if (fd < 0) {
        if (errno == ENOTCAPABLE)
            errno = EXDEV;
        return -1;
    }
    struct stat parent, opened;
    if (how->resolve & RESOLVE_NO_XDEV) {
        if (fstat(dir, &parent) < 0 || fstat(fd, &opened) < 0) {
            close_keep_errno(fd);
            return -1;
        }
        if (parent.st_dev != opened.st_dev) {
            close(fd);
            errno = EXDEV;
            return -1;
        }
    }
    return fd;
}

int renameat2(int from_dir, const char *from, int to_dir, const char *to, unsigned flags) {
    if (!flags)
        return renameat(from_dir, from, to_dir, to);
    if (flags != RENAME_NOREPLACE && flags != RENAME_EXCHANGE) {
        errno = EINVAL;
        return -1;
    }
    return renameatx_np(from_dir, from, to_dir, to, flags == RENAME_NOREPLACE ? RENAME_EXCL : RENAME_SWAP);
}

/* Anonymous files */

static const char seal_attribute[] = "org.term-llm.memfd";

struct seal_record {
    int seals;
    char name[60];
};

/* The read-only twin of each sealable file created by this process, opened
 * before its name was removed. */
static pthread_mutex_t twins_lock = PTHREAD_MUTEX_INITIALIZER;
static struct twin {
    int fd; /* stored plus one, so zero means unused */
    dev_t device;
    ino_t inode;
} twins[64];

static bool seal_read(int fd, struct seal_record *record) {
    struct stat st;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_nlink == 0 && st.st_uid == geteuid() &&
        fgetxattr(fd, seal_attribute, record, sizeof *record, 0, 0) == (ssize_t)sizeof *record &&
        memchr(record->name, 0, sizeof record->name))
        return true;
    errno = EINVAL;
    return false;
}

static bool seal_write(int fd, const struct seal_record *record) {
    return fsetxattr(fd, seal_attribute, record, sizeof *record, 0, 0) == 0;
}

/* Drop twins whose file is no longer open elsewhere in this process. */
static void twins_sweep(void) {
    struct proc_fdinfo list[1024];
    int bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, list, sizeof list);
    if (bytes <= 0 || bytes == (int)sizeof list)
        return;
    for (size_t i = 0; i < sizeof twins / sizeof *twins; i++) {
        if (!twins[i].fd)
            continue;
        bool used = false;
        for (size_t j = 0; !used && j < (size_t)bytes / sizeof *list; j++) {
            struct stat st;
            int fd = list[j].proc_fd;
            used = list[j].proc_fdtype == PROX_FDTYPE_VNODE && fd != twins[i].fd - 1 &&
                   fstat(fd, &st) == 0 && st.st_dev == twins[i].device && st.st_ino == twins[i].inode;
        }
        if (!used) {
            close(twins[i].fd - 1);
            twins[i].fd = 0;
        }
    }
}

static bool twin_store(int fd, int twin) {
    struct stat st;
    if (fstat(fd, &st) < 0)
        return false;
    bool stored = false;
    pthread_mutex_lock(&twins_lock);
    twins_sweep();
    for (size_t i = 0; !stored && i < sizeof twins / sizeof *twins; i++) {
        if (twins[i].fd)
            continue;
        twins[i] = (struct twin){twin + 1, st.st_dev, st.st_ino};
        stored = true;
    }
    pthread_mutex_unlock(&twins_lock);
    if (!stored)
        errno = EMFILE;
    return stored;
}

static int twin_take(int fd) {
    struct stat st;
    int twin = -1;
    if (fstat(fd, &st) < 0)
        return -1;
    pthread_mutex_lock(&twins_lock);
    for (size_t i = 0; twin < 0 && i < sizeof twins / sizeof *twins; i++) {
        if (twins[i].fd && twins[i].device == st.st_dev && twins[i].inode == st.st_ino) {
            twin = twins[i].fd - 1;
            twins[i].fd = 0;
        }
    }
    pthread_mutex_unlock(&twins_lock);
    return twin;
}

int memfd_create(const char *name, unsigned flags) {
    struct seal_record record = {.seals = flags & MFD_ALLOW_SEALING ? 0 : F_SEAL_SEAL};
    if ((flags & ~(MFD_CLOEXEC | MFD_ALLOW_SEALING)) || strlen(name) >= sizeof record.name) {
        errno = EINVAL;
        return -1;
    }
    strlcpy(record.name, name, sizeof record.name);

    /* The per-user directory is private to this account. */
    char path[PATH_MAX];
    size_t used = confstr(_CS_DARWIN_USER_TEMP_DIR, path, sizeof path);
    if (!used || used > sizeof path - sizeof "term-llm-XXXXXXXXXX") {
        errno = ENAMETOOLONG;
        return -1;
    }
    strlcat(path, "term-llm-XXXXXXXXXX", sizeof path);
    int fd = mkostemp(path, flags & MFD_CLOEXEC ? O_CLOEXEC : 0);
    if (fd < 0)
        return -1;
    int twin = flags & MFD_ALLOW_SEALING ? open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW) : -1;
    /* Keep low descriptor numbers free for callers that assign them. */
    if (twin >= 0) {
        int high = fcntl(twin, F_DUPFD_CLOEXEC, 64);
        close(twin);
        twin = high;
    }
    int saved = errno;
    bool ok = unlink(path) == 0 && seal_write(fd, &record);
    if (ok && (flags & MFD_ALLOW_SEALING)) {
        struct stat a, b;
        if (twin < 0)
            errno = saved;
        ok = twin >= 0 && fstat(fd, &a) == 0 && fstat(twin, &b) == 0 && a.st_dev == b.st_dev &&
             a.st_ino == b.st_ino && twin_store(fd, twin);
    }
    if (!ok) {
        if (twin >= 0)
            close_keep_errno(twin);
        close_keep_errno(fd);
        return -1;
    }
    return fd;
}

bool term_mac_memfd_named(int fd, const char *name) {
    struct seal_record record;
    return seal_read(fd, &record) && !strcmp(record.name, name);
}

int term_mac_get_seals(int fd) {
    struct seal_record record;
    return seal_read(fd, &record) ? record.seals : -1;
}

int term_mac_add_seals(int fd, int seals) {
    struct seal_record record;
    if (!seal_read(fd, &record) || (seals & ~(F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE))) {
        errno = EINVAL;
        return -1;
    }
    if (record.seals & F_SEAL_SEAL) {
        errno = EPERM;
        return -1;
    }
    record.seals |= seals;
    if (!seal_write(fd, &record))
        return -1;
    if (!(seals & F_SEAL_WRITE))
        return 0;
    int descriptor_flags = fcntl(fd, F_GETFD), twin = twin_take(fd);
    if (twin < 0) {
        /* A worker sealing a file it inherited cannot open a read-only
         * descriptor for the unlinked inode. It must not write again; the
         * parent's integrity check is the recorded seal. */
        return 0;
    }
    off_t offset = lseek(fd, 0, SEEK_CUR);
    int rc = offset < 0 || descriptor_flags < 0 || lseek(twin, offset, SEEK_SET) < 0 || dup2(twin, fd) < 0 ||
             fcntl(fd, F_SETFD, descriptor_flags) < 0 ? -1 : 0;
    close_keep_errno(twin);
    return rc;
}

int term_mac_store_lock(const char *path) {
    char name[PATH_MAX];
    struct stat st, named;
    if ((size_t)snprintf(name, sizeof name, "%s.lock", path) >= sizeof name) {
        errno = ENAMETOOLONG;
        return -1;
    }
    int fd = open(name, O_CLOEXEC | O_RDWR | O_CREAT | O_NOFOLLOW, 0600);
    if (fd < 0)
        return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) < 0) {
        close_keep_errno(fd);
        return -1;
    }
    if (fstat(fd, &st) < 0 || lstat(name, &named) < 0 || !S_ISREG(st.st_mode) || st.st_uid != geteuid() ||
        (st.st_mode & 077) || st.st_nlink != 1 || st.st_dev != named.st_dev || st.st_ino != named.st_ino) {
        close(fd);
        errno = EPERM;
        return -1;
    }
    return fd;
}

/* Descriptors and sockets */

int close_range(unsigned first, unsigned last, int flags) {
    if (flags || first > last) {
        errno = EINVAL;
        return -1;
    }
    /* List in a fixed buffer: this runs between fork and exec. Entries come
     * lowest first, so repeat until nothing in range remains. */
    for (;;) {
        struct proc_fdinfo list[512];
        int bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, list, sizeof list);
        if (bytes <= 0)
            break;
        size_t count = (size_t)bytes / sizeof *list;
        bool closed = false;
        for (size_t i = 0; i < count; i++) {
            unsigned fd = (unsigned)list[i].proc_fd;
            if (fd >= first && fd <= last && close((int)fd) == 0)
                closed = true;
        }
        if (count < sizeof list / sizeof *list)
            return 0;
        if (!closed)
            break;
    }
    /* More low descriptors than the buffer holds, or no listing. */
    int limit = getdtablesize();
    for (unsigned fd = first; fd <= last && fd < (unsigned)limit; fd++)
        (void)close((int)fd);
    return 0;
}

static int socket_flags(int fd, int type) {
    if ((type & SOCK_CLOEXEC) && fcntl(fd, F_SETFD, FD_CLOEXEC) < 0)
        return -1;
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0)
        return -1;
    /* An accepted socket inherits O_NONBLOCK on Darwin but not on Linux. */
    flags = type & SOCK_NONBLOCK ? flags | O_NONBLOCK : flags & ~O_NONBLOCK;
    return fcntl(fd, F_SETFL, flags);
}

int term_mac_socket(int domain, int type, int protocol) {
    int fd = socket(domain, type & ~(SOCK_CLOEXEC | SOCK_NONBLOCK), protocol);
    if (fd >= 0 && socket_flags(fd, type) < 0) {
        close_keep_errno(fd);
        return -1;
    }
    return fd;
}

int term_mac_socketpair(int domain, int type, int protocol, int fds[2]) {
    int made[2];
    if (socketpair(domain, type & ~(SOCK_CLOEXEC | SOCK_NONBLOCK), protocol, made) < 0)
        return -1;
    if (socket_flags(made[0], type) < 0 || socket_flags(made[1], type) < 0) {
        close_keep_errno(made[0]);
        close_keep_errno(made[1]);
        return -1;
    }
    fds[0] = made[0];
    fds[1] = made[1];
    return 0;
}

/* Linux accepts SHUT_RD on a stream whose peer already finished writing. */
int term_mac_shutdown(int fd, int how) {
    int rc = shutdown(fd, how);
    if (rc == 0 || how != SHUT_RD || errno != ENOTCONN)
        return rc;
    struct sockaddr_storage peer;
    socklen_t length = sizeof peer;
    return getpeername(fd, (struct sockaddr *)&peer, &length);
}

int accept4(int fd, struct sockaddr *address, socklen_t *length, int flags) {
    int client = accept(fd, address, length);
    if (client >= 0 && socket_flags(client, flags) < 0) {
        close_keep_errno(client);
        return -1;
    }
    return client;
}

int term_mac_event(void) {
    struct kevent event;
    int queue = kqueue();
    if (queue < 0)
        return -1;
    EV_SET(&event, 1, EVFILT_USER, EV_ADD | EV_CLEAR, 0, 0, NULL);
    if (fcntl(queue, F_SETFD, FD_CLOEXEC) < 0 || kevent(queue, &event, 1, NULL, 0, NULL) < 0) {
        close_keep_errno(queue);
        return -1;
    }
    return queue;
}

void term_mac_event_notify(int fd) {
    struct kevent event;
    int saved = errno;
    EV_SET(&event, 1, EVFILT_USER, 0, NOTE_TRIGGER, 0, NULL);
    while (kevent(fd, &event, 1, NULL, 0, NULL) < 0 && errno == EINTR) {}
    errno = saved;
}

void term_mac_event_consume(int fd) {
    struct kevent event;
    const struct timespec now = {0};
    int saved = errno;
    while (kevent(fd, NULL, 0, &event, 1, &now) < 0 && errno == EINTR) {}
    errno = saved;
}

int term_mac_peer_closed(int fd) {
    int queue = kqueue();
    if (queue < 0)
        return -1;
    struct kevent change, event;
    const struct timespec now = {0};
    EV_SET(&change, fd, EVFILT_READ, EV_ADD, 0, 0, NULL);
    int count;
    do {
        count = kevent(queue, &change, 1, &event, 1, &now);
    } while (count < 0 && errno == EINTR);
    close_keep_errno(queue);
    if (count < 0 || (count && (event.flags & EV_ERROR)))
        return -1;
    return count && (event.flags & EV_EOF);
}

int term_mac_wait_input(int fd, int client, int timeout_ms) {
    int queue = kqueue();
    if (queue < 0)
        return 0;
    struct kevent changes[2], events[2];
    EV_SET(&changes[0], fd, EVFILT_READ, EV_ADD, 0, 0, NULL);
    /* Edge-triggered, so pipelined request bytes wake this only once. */
    EV_SET(&changes[1], client, EVFILT_READ, EV_ADD | EV_CLEAR, 0, 0, NULL);
    int pending = client >= 0 ? 2 : 1, result = -1;
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    while (result < 0) {
        clock_gettime(CLOCK_MONOTONIC, &now);
        long long left = timeout_ms - ((now.tv_sec - start.tv_sec) * 1000LL + (now.tv_nsec - start.tv_nsec) / 1000000);
        if (left < 0)
            left = 0;
        struct timespec wait = {left / 1000, (left % 1000) * 1000000};
        int count = kevent(queue, changes, pending, events, 2, timeout_ms < 0 ? NULL : &wait);
        if (count < 0) {
            if (errno != EINTR)
                result = 0;
            continue;
        }
        pending = 0;
        if (!count)
            result = 2;
        for (int i = 0; i < count; i++) {
            if (events[i].flags & EV_ERROR)
                result = 0;
            else if ((int)events[i].ident == client && (events[i].flags & EV_EOF))
                result = 0;
            else if ((int)events[i].ident == fd && result < 0)
                result = 1;
        }
    }
    close(queue);
    return result;
}

/* Signals, waiting and processes */

int sigtimedwait(const sigset_t *set, siginfo_t *info, const struct timespec *timeout) {
    if (info || !timeout || timeout->tv_sec || timeout->tv_nsec) {
        errno = EINVAL;
        return -1;
    }
    sigset_t pending;
    if (sigpending(&pending) < 0)
        return -1;
    for (int number = 1; number < NSIG; number++) {
        if (sigismember(set, number) == 1 && sigismember(&pending, number) == 1) {
            sigset_t one;
            int received;
            sigemptyset(&one);
            sigaddset(&one, number);
            int rc = sigwait(&one, &received);
            if (rc) {
                errno = rc;
                return -1;
            }
            return received;
        }
    }
    errno = EAGAIN;
    return -1;
}

int pthread_cond_clockwait(pthread_cond_t *cond, pthread_mutex_t *mutex, clockid_t clock,
                           const struct timespec *deadline) {
    struct timespec now;
    if (clock_gettime(clock, &now) < 0)
        return errno;
    struct timespec left = {deadline->tv_sec - now.tv_sec, deadline->tv_nsec - now.tv_nsec};
    if (left.tv_nsec < 0) {
        left.tv_nsec += 1000000000;
        left.tv_sec--;
    }
    if (left.tv_sec < 0)
        return ETIMEDOUT;
    return pthread_cond_timedwait_relative_np(cond, mutex, &left);
}

int term_mac_pidfd_open(pid_t pid, unsigned flags) {
    if (flags || pid <= 0) {
        errno = EINVAL;
        return -1;
    }
    int queue = kqueue();
    if (queue < 0)
        return -1;
    struct kevent change;
    EV_SET(&change, pid, EVFILT_PROC, EV_ADD, NOTE_EXIT, 0, NULL);
    if (kevent(queue, &change, 1, NULL, 0, NULL) == 0)
        return queue;
    /* A child that already exited cannot be watched. If it is still ours to
     * reap, return a descriptor that is readable immediately. */
    siginfo_t info = {0};
    if (errno == ESRCH && waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) == 0 && info.si_pid == pid) {
        EV_SET(&change, 1, EVFILT_USER, EV_ADD, 0, 0, NULL);
        if (kevent(queue, &change, 1, NULL, 0, NULL) == 0) {
            EV_SET(&change, 1, EVFILT_USER, 0, NOTE_TRIGGER, 0, NULL);
            if (kevent(queue, &change, 1, NULL, 0, NULL) == 0)
                return queue;
        }
    } else {
        errno = ESRCH;
    }
    close_keep_errno(queue);
    return -1;
}

int term_mac_execve(const char *path, char *const argv[], char *const envp[]) {
    if (!strcmp(path, "/proc/self/exe")) {
        if (!*executable) {
            errno = ENOENT;
            return -1;
        }
        path = executable;
    }
    static const char *const tools[][3] = {
        {"/usr/bin/rg", "/opt/homebrew/bin/rg", "/usr/local/bin/rg"},
        {"/usr/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"},
        {"/usr/bin/ffprobe", "/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe"},
    };
    for (size_t i = 0; i < sizeof tools / sizeof *tools; i++) {
        if (strcmp(path, tools[i][0]))
            continue;
        for (size_t j = 1; j < 3 && access(path, X_OK) < 0; j++)
            path = tools[i][j];
        break;
    }
    return execve(path, argv, envp);
}

int fexecve(int fd, char *const argv[], char *const envp[]) {
    struct stat pinned, named;
    if (!argv[0] || argv[0][0] != '/') {
        errno = EINVAL;
        return -1;
    }
    if (fstat(fd, &pinned) < 0 || stat(argv[0], &named) < 0)
        return -1;
    if (pinned.st_dev != named.st_dev || pinned.st_ino != named.st_ino) {
        errno = ESTALE;
        return -1;
    }
    return execve(argv[0], argv, envp);
}

int execveat(int fd, const char *path, char *const argv[], char *const envp[], int flags) {
    char name[PATH_MAX], magic[2];
    struct stat pinned, named;
    if (*path || flags != AT_EMPTY_PATH) {
        errno = EINVAL;
        return -1;
    }
    if (fcntl(fd, F_GETPATH, name) < 0 || fstat(fd, &pinned) < 0 || lstat(name, &named) < 0)
        return -1;
    if (pinned.st_dev != named.st_dev || pinned.st_ino != named.st_ino) {
        errno = ESTALE;
        return -1;
    }
    if (pread(fd, magic, sizeof magic, 0) != (ssize_t)sizeof magic || !memcmp(magic, "#!", 2)) {
        errno = ENOENT;
        return -1;
    }
    return execve(name, argv, envp);
}

/* Signal target when owner exits. Runs in a process detached from both. */
static _Noreturn void watch_parent(pid_t owner, pid_t target, int number, int ready) {
    sigset_t all;
    sigfillset(&all);
    sigprocmask(SIG_SETMASK, &all, NULL);
    (void)setsid();
    (void)chdir("/");
    if (ready != 0 && dup2(ready, 0) < 0)
        _exit(1);
    (void)close_range(1, UINT_MAX, 0);
    int queue = kqueue();
    struct kevent changes[2], events[2];
    EV_SET(&changes[0], owner, EVFILT_PROC, EV_ADD, NOTE_EXIT, 0, NULL);
    EV_SET(&changes[1], target, EVFILT_PROC, EV_ADD, NOTE_EXIT, 0, NULL);
    if (queue < 0 || kevent(queue, changes, 2, NULL, 0, NULL) < 0 || write(0, "", 1) != 1)
        _exit(1);
    close(0);
    int count;
    do {
        count = kevent(queue, NULL, 0, events, 2, NULL);
    } while (count < 0 && errno == EINTR);
    for (int i = 0; i < count; i++)
        if ((pid_t)events[i].ident == target)
            _exit(0);
    if (count > 0)
        (void)kill(target, number);
    _exit(0);
}

/* Only async-signal-safe calls: this normally runs between fork and exec. */
static int parent_death_signal(int number) {
    pid_t owner = getppid(), target = getpid();
    int ready[2];
    if (owner <= 1 || number <= 0 || number >= NSIG) {
        errno = EINVAL;
        return -1;
    }
    if (pipe(ready) < 0)
        return -1;
    pid_t middle = fork();
    if (middle == 0) {
        pid_t watcher = fork();
        if (watcher == 0)
            watch_parent(owner, target, number, ready[1]);
        _exit(watcher < 0);
    }
    close_keep_errno(ready[1]);
    char byte;
    ssize_t n = -1;
    if (middle > 0) {
        while (waitpid(middle, NULL, 0) < 0 && errno == EINTR) {}
        do {
            n = read(ready[0], &byte, 1);
        } while (n < 0 && errno == EINTR);
        if (!n)
            errno = ESRCH;
    }
    close_keep_errno(ready[0]);
    return n == 1 ? 0 : -1;
}

int term_mac_prctl(int option, unsigned long value) {
    if (option == PR_SET_PDEATHSIG)
        return parent_death_signal((int)value);
    if (option == PR_SET_NO_NEW_PRIVS && value == 1)
        return 0;
    errno = EINVAL;
    return -1;
}
#endif
