#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/mcp/mcp.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

int mp_cancel_fd = -1;

bool mp_cancelled(void) {
    if (mp_cancel_fd < 0) return false;
    struct pollfd p = {.fd = mp_cancel_fd, .events = POLLIN};
    int n;
    do { n = poll(&p, 1, 0); } while (n < 0 && errno == EINTR);
    return n != 0;
}

static int io_remaining(uint64_t end, const char **err) {
    if (mp_cancelled()) {
        *err = "MCP interrupted";
        return 0;
    }
    uint64_t now = mp_now();
    if (now >= end) {
        *err = "MCP stdio deadline exceeded";
        return 0;
    }
    return end - now > INT_MAX ? INT_MAX : (int)(end - now);
}

static int io_nonblock(int fd, uint64_t end, const char **err) {
    while (io_remaining(end, err)) {
        int flags = fcntl(fd, F_GETFL);
        if (flags >= 0 && ((flags & O_NONBLOCK) ||
                          fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0)) return 0;
        if (errno != EINTR) {
            *err = "MCP stdio pipe unavailable";
            return -1;
        }
    }
    return -1;
}

static int io_wait(int fd, short events, uint64_t end, const char **err) {
    struct pollfd p[] = {{.fd = fd, .events = events}, {.fd = mp_cancel_fd, .events = POLLIN}};
    int left;
    while ((left = io_remaining(end, err)) > 0) {
        int n = poll(p, 2, left);
        if (n == 0 || (n < 0 && errno == EINTR)) continue;
        if (n > 0 && p[1].revents) {
            *err = "MCP interrupted";
            return -1;
        }
        // HUP/ERR still merit an I/O attempt: reads can drain bytes on HUP.
        if (n > 0 && !(p[0].revents & POLLNVAL)) return 0;
        *err = "MCP stdio poll failed";
        return -1;
    }
    return -1;
}

int mp_write(Mp *s, const char *line, uint64_t end, const char **err) {
    size_t len = strnlen(line, MP_CAP + 1u);
    if (len > MP_CAP) {
        *err = "MCP stdio record too large";
        return -1;
    }
    if (memchr(line, '\n', len)) {
        *err = "MCP stdio request contains a line break";
        return -1;
    }
    if (io_nonblock(s->wr, end, err) < 0) return -1;

    // Block SIGPIPE only here. Consume an EPIPE-generated signal before
    // restoring the mask, but leave any preexisting pending SIGPIPE alone.
    sigset_t pipe, before, pending;
    sigemptyset(&pipe);
    sigaddset(&pipe, SIGPIPE);
    if (pthread_sigmask(SIG_BLOCK, &pipe, &before) != 0) {
        *err = "MCP stdio signal mask failed";
        return -1;
    }
    int result = -1;
    if (sigpending(&pending) != 0) {
        *err = "MCP stdio signal check failed";
        goto restore;
    }
    char lf = '\n';
    size_t sent = 0;
    while (sent <= len && io_remaining(end, err)) {
        struct iovec vec[] = {
            { .iov_base = (void *)(line + sent), .iov_len = len - sent },
            { .iov_base = &lf, .iov_len = 1 },
        };
        ssize_t n = writev(s->wr, vec, 2);
        if (n > 0) sent += (size_t)n;
        else if (n < 0 && errno == EINTR) continue;
        else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            if (io_wait(s->wr, POLLOUT, end, err) < 0) break;
        } else {
            if (n < 0 && errno == EPIPE && !sigismember(&pending, SIGPIPE)) {
                const struct timespec immediate = {0};
                while (sigtimedwait(&pipe, NULL, &immediate) < 0 && errno == EINTR) {}
            }
            *err = "MCP stdio write failed";
            break;
        }
    }
    if (sent > len) result = 0;
    else if (sent) {
        // This record cannot be retried or followed by another on this pipe.
        close(s->wr);
        s->wr = -1;
    }
restore:
    pthread_sigmask(SIG_SETMASK, &before, NULL);
    return result;
}

char *mp_read(Mp *s, uint64_t end, const char **err) {
    if (io_nonblock(s->rd, end, err) < 0) return NULL;
    if (!s->pending) {
        s->pending = malloc(MP_CAP + 1u);
        if (!s->pending) {
            *err = "MCP stdio out of memory";
            return NULL;
        }
    }
    size_t scanned = 0;
    while (io_remaining(end, err)) {
        char *lf = memchr(s->pending + scanned, '\n', s->used - scanned);
        if (lf) {
            size_t len = (size_t)(lf - s->pending);
            bool invalid = memchr(s->pending, '\0', len) != NULL;
            char *line = invalid ? NULL : malloc(len + 1);
            if (!invalid && !line) {
                *err = "MCP stdio out of memory";
                return NULL;
            }
            if (line) {
                memcpy(line, s->pending, len);
                line[len] = '\0';
            }
            s->used -= len + 1;
            memmove(s->pending, lf + 1, s->used);
            if (invalid) *err = "MCP stdio record contains a NUL byte";
            return line;
        }
        if (s->used > MP_CAP) {
            *err = "MCP stdio record too large";
            return NULL;
        }
        scanned = s->used;
        ssize_t n = read(s->rd, s->pending + s->used, MP_CAP + 1u - s->used);
        if (n > 0) s->used += (size_t)n;
        else if (n == 0) {
            *err = s->used ? "MCP stdio closed mid-record" : "MCP stdio closed";
            return NULL;
        } else if (errno == EINTR) continue;
        else if (errno == EAGAIN || errno == EWOULDBLOCK) {
            if (io_wait(s->rd, POLLIN, end, err) < 0) return NULL;
        } else {
            *err = "MCP stdio read failed";
            return NULL;
        }
    }
    return NULL;
}
