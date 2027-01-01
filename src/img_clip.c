#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include <stddef.h>
#include <stdint.h>

#if defined(__linux__)
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int64_t img_clip_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int img_clip_remaining(int64_t deadline) {
    int64_t now = img_clip_ms();
    return now < 0 || now >= deadline ? 0 : (int)(deadline - now);
}

// Do not inherit the CLI's environment: it may contain provider credentials.
static int img_clip_env(char **env, const char *const *names) {
    size_t i = 0;
    for (; *names; ++names) {
        const char *value = getenv(*names);
        if (!value) continue;
        size_t key = strlen(*names), len = strlen(value) + 1;
        env[i] = malloc(key + 1 + len);
        if (!env[i]) return -1;
        memcpy(env[i], *names, key);
        env[i][key] = '=';
        memcpy(env[i] + key + 1, value, len);
        ++i;
    }
    return 0;
}

// Accept only a local X11 display with a numeric display and optional screen.
static int img_clip_local_x(const char *display) {
    if (!display) return 0;
    if (strncmp(display, "unix:", 5) == 0) display += 4;
    else if (strncmp(display, "unix/:", 6) == 0) display += 5;
    if (*display++ != ':' || *display < '0' || *display > '9') return 0;
    display += strspn(display, "0123456789");
    if (*display == '.') {
        ++display;
        size_t digits = strspn(display, "0123456789");
        if (!digits) return 0;
        display += digits;
    }
    return *display == '\0';
}

static int img_clip_spawn(pid_t *pid, char **argv, char **env, int *fds) {
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attr;
    int err = posix_spawn_file_actions_init(&actions);
    if (err) return err;
    err = posix_spawnattr_init(&attr);
    if (!err) {
        if (!(err = posix_spawn_file_actions_adddup2(&actions, fds[0], STDIN_FILENO)) &&
            !(err = posix_spawn_file_actions_addclose(&actions, fds[0])) &&
            !(err = posix_spawn_file_actions_addclose(&actions, fds[1])) &&
            !(err = posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, "/dev/null", O_WRONLY, 0)) &&
            !(err = posix_spawn_file_actions_adddup2(&actions, STDOUT_FILENO, STDERR_FILENO)) &&
            !(err = posix_spawnattr_setpgroup(&attr, 0)) &&
            !(err = posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP))) {
            err = posix_spawn(pid, argv[0], &actions, &attr, argv, env);
        }
        posix_spawnattr_destroy(&attr);
    }
    posix_spawn_file_actions_destroy(&actions);
    return err;
}

// 0: success; -1: could not start the helper; 1: failed after starting.
static int img_clip_copy(char **argv, char **env, const uint8_t *data, size_t n) {
    int64_t start = img_clip_ms();
    int fds[2];
    if (start < 0 || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) != 0) return -1;
    const int64_t deadline = start + 3000;
    // Keep child file actions safe even if the caller closed a standard fd.
    for (int i = 0; i < 2; ++i) {
        if (fds[i] > STDERR_FILENO) continue;
        int fd = fcntl(fds[i], F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
        if (fd < 0) {
            close(fds[0]);
            close(fds[1]);
            return -1;
        }
        close(fds[i]);
        fds[i] = fd;
    }
    pid_t pid;
    int err = img_clip_spawn(&pid, argv, env, fds);
    close(fds[0]);
    if (err) {
        close(fds[1]);
        return -1;
    }

    // Nonblocking only on the sending side; an early exit cannot raise SIGPIPE.
    size_t sent = 0;
    while (sent < n) {
        int left = img_clip_remaining(deadline);
        if (!left) break;
        ssize_t wrote = send(fds[1], data + sent, n - sent, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (wrote > 0) sent += (size_t)wrote;
        else if (wrote < 0 && errno == EINTR) continue;
        else if (wrote < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd out = {fds[1], POLLOUT, 0};
            if (poll(&out, 1, left) < 0 && errno != EINTR) break;
        } else break;
    }
    if (sent == n) shutdown(fds[1], SHUT_WR);
    // Keep stdin open on failed transfers until after killing the helper so
    // that EOF does not invite it to claim ownership of a partial image.
    if (sent == n) {
        for (;;) {
            int left = img_clip_remaining(deadline);
            if (!left) break;
            int status;
            pid_t reaped = waitpid(pid, &status, WNOHANG);
            if (reaped == pid) {
                close(fds[1]);
                // On success the clipboard owner stays in the background.
                return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? 0 : 1;
            }
            if (reaped < 0 && errno != EINTR) {
                close(fds[1]);
                return 1;
            }
            poll(NULL, 0, left < 10 ? left : 10);
        }
    }
    kill(-pid, SIGKILL);
    close(fds[1]);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    return 1;
}
#endif

uint64_t term_img_clip(const uint8_t *data, size_t n, uint64_t gif) {
#if defined(__linux__)
    if (!data || !n || n > (25u << 20)) return 1;
    const char *wayland = getenv("WAYLAND_DISPLAY");
    int local_x = img_clip_local_x(getenv("DISPLAY"));
    if ((!wayland || !*wayland) && !local_x) return 1;
    char *env[6] = {0};
    const char *const names[] = {"WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DISPLAY", "XAUTHORITY", "HOME", NULL};
    int result = -1;
    if (img_clip_env(env, names) == 0) {
        char *mime = gif ? "image/gif" : "image/png";
        if (wayland && *wayland) {
            char *argv[] = {"/usr/bin/wl-copy", "--type", mime, NULL};
            result = img_clip_copy(argv, env, data, n);
        }
        if (result < 0 && local_x) {
            char *argv[] = {"/usr/bin/xclip", "-selection", "clipboard", "-t", mime, NULL};
            result = img_clip_copy(argv, env, data, n);
        }
    }
    for (size_t i = 0; env[i]; ++i) free(env[i]);
    return result == 0 ? 0 : 1;
#else
    (void)data;
    (void)n;
    (void)gif;
    return 1;
#endif
}
