/* Linux interfaces used by the native sources, implemented for macOS.
 *
 * Sources that need it include it explicitly; it is empty on Linux. Emulations
 * either keep the property their callers rely on or fail. The exceptions, which
 * macOS cannot provide, are noted where they occur. */
#ifndef TERM_MACOS_COMPAT_H
#define TERM_MACOS_COMPAT_H
#if defined(__APPLE__) && !defined(__ASSEMBLER__)

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#include <xlocale.h>

#include <crt_externs.h>
#define environ (*_NSGetEnviron())

#define st_atim st_atimespec
#define st_mtim st_mtimespec
#define st_ctim st_ctimespec

/* Darwin's CLOCK_MONOTONIC counts time asleep, like CLOCK_BOOTTIME. Blood's
 * clock stops, as CLOCK_MONOTONIC does on Linux; deadlines are shared with it. */
#define CLOCK_BOOTTIME _CLOCK_MONOTONIC
#undef CLOCK_MONOTONIC
#define CLOCK_MONOTONIC CLOCK_UPTIME_RAW

/* A descriptor that identifies an inode. Unlike Linux it needs read access,
 * and opening a FIFO blocks: add O_NONBLOCK (ignored by Linux for O_PATH)
 * wherever the final component has not been vetted. */
#define O_PATH O_EVTONLY

static inline void explicit_bzero(void *p, size_t n) { (void)memset_s(p, n, 0, n); }

static inline int clearenv(void) {
    environ[0] = NULL;
    return 0;
}
static inline void *memrchr(const void *p, int c, size_t n) {
    const unsigned char *bytes = (const unsigned char *)p;
    while (n)
        if (bytes[--n] == (unsigned char)c)
            return (void *)(uintptr_t)(bytes + n);
    return NULL;
}

#define GRND_NONBLOCK 1u
static inline ssize_t getrandom(void *p, size_t n, unsigned flags) {
    (void)flags;
    arc4random_buf(p, n);
    return (ssize_t)n;
}

/* Reopen the inode pinned by fd, as Linux does through /proc/self/fd. */
int term_mac_reopen(int fd, int flags);
/* Rewrite the system's own root aliases (/tmp, /var, /etc) in an absolute path
 * to /private, so walks that reject symlinks accept them. Only these fixed,
 * root-owned links are resolved. Returns false if the result does not fit. */
bool term_mac_root_alias(char *path, size_t capacity);
/* Absolute path of this executable, captured at startup. */
const char *term_mac_executable(void);

/* Anonymous files. A write seal swaps fd for a read-only descriptor, so the
 * kernel enforces it for fd and everything inheriting it; no other writable
 * duplicate may exist. Size seals are advisory: peers are our own workers. */
#define MFD_CLOEXEC 1u
#define MFD_ALLOW_SEALING 2u
#define F_ADD_SEALS 1033
#define F_GET_SEALS 1034
#define F_SEAL_SEAL 1
#define F_SEAL_SHRINK 2
#define F_SEAL_GROW 4
#define F_SEAL_WRITE 8
int memfd_create(const char *name, unsigned flags);
bool term_mac_memfd_named(int fd, const char *name);
int term_mac_add_seals(int fd, int seals);
int term_mac_get_seals(int fd);
#define TERM_MAC_FCNTL(fd, cmd, arg, ...)                                      \
    ((cmd) == F_ADD_SEALS ? term_mac_add_seals((fd), (int)(intptr_t)(arg))     \
     : (cmd) == F_GET_SEALS ? term_mac_get_seals(fd)                           \
                            : (fcntl)((fd), (cmd), (arg)))
#define fcntl(...) TERM_MAC_FCNTL(__VA_ARGS__, 0, 0)

/* Lock a store for one process with "<path>.lock". On Darwin flock conflicts
 * with the fcntl locks SQLite takes, so the database itself cannot carry the
 * lease. Returns the descriptor holding the lock, or -1 with errno set to
 * EWOULDBLOCK if another process holds it. */
int term_mac_store_lock(const char *path);

/* Close every descriptor in [first, last]. Async-signal-safe. */
int close_range(unsigned first, unsigned last, int flags);

#define RENAME_NOREPLACE 1u
#define RENAME_EXCHANGE 2u
int renameat2(int from_dir, const char *from, int to_dir, const char *to, unsigned flags);

#define SOCK_NONBLOCK 0x10000000
#define SOCK_CLOEXEC 0x20000000
int term_mac_socket(int domain, int type, int protocol);
int term_mac_socketpair(int domain, int type, int protocol, int fds[2]);
int term_mac_shutdown(int fd, int how);
int accept4(int fd, struct sockaddr *address, socklen_t *length, int flags);
#define socket(d, t, p) term_mac_socket(d, t, p)
#define shutdown(fd, how) term_mac_shutdown(fd, how)
#define socketpair(d, t, p, v) term_mac_socketpair(d, t, p, v)

/* A pollable, edge-cleared event in place of eventfd. */
int term_mac_event(void);
void term_mac_event_notify(int fd);
void term_mac_event_consume(int fd);

/* 1 once the peer has shut down or closed its sending side, 0 before, -1 on
 * error. Darwin has no POLLRDHUP. */
int term_mac_peer_closed(int fd);
/* Wait for input on fd or for client's peer to close: 1 input, 0 closed or
 * failed, 2 timed out. Pending input on client is not a disconnect. */
int term_mac_wait_input(int fd, int client, int timeout_ms);

/* Only zero timeouts, used to discard a pending signal, are supported. */
int sigtimedwait(const sigset_t *set, siginfo_t *info, const struct timespec *timeout);
int pthread_cond_clockwait(pthread_cond_t *cond, pthread_mutex_t *mutex, clockid_t clock,
                           const struct timespec *deadline);

/* Execute "/proc/self/exe" as this executable, and the media and search tools
 * named under /usr/bin from Homebrew when absent there. Async-signal-safe. */
int term_mac_execve(const char *path, char *const argv[], char *const envp[]);
#define execve(p, a, e) term_mac_execve(p, a, e)
#define AT_EMPTY_PATH 0x1000
/* Neither call can execute a descriptor on Darwin. Both check that a name
 * still refers to the pinned inode: fexecve uses argv[0]; execveat uses the
 * inode's own name, supports only an empty path, and like a close-on-exec fd refuses scripts. */
int fexecve(int fd, char *const argv[], char *const envp[]);
int execveat(int fd, const char *path, char *const argv[], char *const envp[], int flags);

/* syscall(2) is used only for openat2 and pidfd_open. */
struct open_how {
    uint64_t flags, mode, resolve;
};
#define RESOLVE_NO_XDEV 1
#define RESOLVE_NO_MAGICLINKS 2
#define RESOLVE_NO_SYMLINKS 4
#define RESOLVE_BENEATH 8
int term_mac_openat2(int dir, const char *path, const struct open_how *how, size_t size);
int term_mac_pidfd_open(pid_t pid, unsigned flags);
#define TERM_MAC_SYS_openat2 term_mac_openat2
#define TERM_MAC_SYS_pidfd_open term_mac_pidfd_open
#define TERM_MAC_SYS_close_range close_range
#define syscall(name, ...) TERM_MAC_##name(__VA_ARGS__)

#endif
#endif
