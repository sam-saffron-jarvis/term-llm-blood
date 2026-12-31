#define _GNU_SOURCE
#include "swarm_native.h"
#include "b1_read.h"
#include "lt.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/wait.h>
#include <unistd.h>

#define SW_OWNER "TERM_LLM_SWARM_OWNER"
#define SW_ROOT "TERM_LLM_SWARM_ROOT"
#define SW_BOARD "TERM_LLM_SWARM_BOARD"
#define SW_WORKSPACE_ROOT "TERM_LLM_SWARM_WORKSPACE_ROOT"
#define SW_JOB_NAME "term-swarm-job"
#define SW_LAUNCH_ERROR "swarm launcher failed"
#define SW_MEMBER_ERROR "member process failed"

enum {
    SLOT_COUNT = 128, JOB_MAX = 1024 * 1024, PACKET_MAX = 64 * 1024,
    ROOT_MAX = 2048, BOARD_FD = 3, WORKSPACE_FD = 4, FIRST_TEMP_FD = 5,
    SIZE_SEALS = F_SEAL_SEAL | F_SEAL_GROW | F_SEAL_SHRINK,
    INPUT_SEALS = SIZE_SEALS | F_SEAL_WRITE,
    EXEC_FAILED = 127,
};

struct swarm_slot {
    pid_t pid;
    int output;
    size_t len;
    bool eof;
    uint8_t packet[PACKET_MAX];
};

extern int img_valid_root(const char *root);
static struct swarm_slot slots[SLOT_COUNT];
static bool active, broken, checked;
static struct sigaction saved_pipe;
static char parent_root[ROOT_MAX], checked_root[ROOT_MAX];
static char parent_workspace_root[PATH_MAX], checked_workspace_root[PATH_MAX];
static int workspace_fd = -1;

/* A tracked PID is still our child (possibly a zombie), so its PID and group
 * cannot be recycled. Kill the PID as well: setsid may not have run yet. */
static void kill_slot(const struct swarm_slot *slot) {
    if (slot->pid <= 0) return;
    (void)kill(-slot->pid, SIGKILL);
    (void)kill(slot->pid, SIGKILL);
}

static pid_t wait_slot(const struct swarm_slot *slot, int *status, int flags) {
    pid_t result;
    do { result = waitpid(slot->pid, status, flags); } while (result < 0 && errno == EINTR);
    return result;
}

static void release_slot(struct swarm_slot *slot) {
    if (!slot->eof) close(slot->output);
    explicit_bzero(slot->packet, slot->len);
    slot->pid = 0;
    slot->output = -1;
    slot->len = 0;
    slot->eof = false;
}

static void drain_slots(void) {
    for (unsigned i = 0; i < SLOT_COUNT; i++) kill_slot(&slots[i]);
    for (unsigned i = 0; i < SLOT_COUNT; i++) {
        if (slots[i].pid <= 0) continue;
        (void)wait_slot(&slots[i], NULL, 0);
        release_slot(&slots[i]);
    }
}

size_t sw_proc_begin(const char *root, int workspace, uint8_t *out, size_t cap) {
    struct sigaction child, ignore = {.sa_handler = SIG_IGN};
    if (!out || !cap || active || checked || lt_child_mode() != 0 ||
        !root || strnlen(root, sizeof parent_root) >= sizeof parent_root || !img_valid_root(root))
        return sw_error(SW_LAUNCH_ERROR, out, cap);

    // The original path and descriptor were captured *before* consent.
    // Never reopen by name to repair a missing or replaced approved root.
    const char *approved = NULL;
    int pin = -1;
    if (workspace >= 0) {
        approved = b1_workspace_root(workspace);
        if (!approved || strlen(approved) >= sizeof parent_workspace_root ||
            !lt_child_root_valid(workspace, approved) ||
            (pin = fcntl(workspace, F_DUPFD_CLOEXEC, FIRST_TEMP_FD)) < 0)
            return sw_error("approved swarm workspace is unavailable", out, cap);
    }

    /* Don't launch if the surrounding process can auto-reap or otherwise
     * take tracked PIDs out from under waitpid and kill. */
    if (sigaction(SIGCHLD, NULL, &child) < 0 || child.sa_handler != SIG_DFL ||
        (child.sa_flags & SA_NOCLDWAIT) || sigemptyset(&ignore.sa_mask) < 0 ||
        sigaction(SIGPIPE, &ignore, &saved_pipe) < 0) {
        if (pin >= 0) close(pin);
        return sw_error(SW_LAUNCH_ERROR, out, cap);
    }

    workspace_fd = pin;
    if (approved) memcpy(parent_workspace_root, approved, strlen(approved) + 1);
    memcpy(parent_root, root, strlen(root) + 1);
    active = true;
    broken = false;
    return sw_packet(true, NULL, 0, out, cap);
}

void sw_proc_reap(void) {
    drain_slots();
    if (workspace_fd >= 0) close(workspace_fd);
    workspace_fd = -1;
    explicit_bzero(parent_workspace_root, sizeof parent_workspace_root);
    broken = true;
}

size_t sw_proc_stop(uint8_t *out, size_t cap) {
    sw_proc_reap();
    if (active) {
        active = false;
        explicit_bzero(parent_root, sizeof parent_root);
        if (sigaction(SIGPIPE, &saved_pipe, NULL) < 0)
            return sw_error(SW_LAUNCH_ERROR, out, cap);
    }
    return sw_packet(true, NULL, 0, out, cap);
}

static size_t launch_error(uint8_t *out, size_t cap) {
    /* Keep the SIGPIPE guard until the scheduler accounts for admitted jobs
     * and stops. A broken launcher cannot admit work or retain workers. */
    if (!broken) sw_proc_reap();
    return sw_error(SW_LAUNCH_ERROR, out, cap);
}

/* Make dup2 insensitive to closed inherited standard descriptors. */
static int raise_fd(int fd) {
    if (fd < 0 || fd >= FIRST_TEMP_FD) return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, FIRST_TEMP_FD);
    close(fd);
    return moved;
}

static int job_input(const uint8_t *data, size_t len) {
    int fd = raise_fd(memfd_create(SW_JOB_NAME, MFD_ALLOW_SEALING | MFD_CLOEXEC));
    if (fd < 0) return -1;
    while (len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) goto fail;
        data += n;
        len -= (size_t)n;
    }
    if (fcntl(fd, F_ADD_SEALS, INPUT_SEALS) == 0 && lseek(fd, 0, SEEK_SET) == 0) return fd;
fail:
    close(fd);
    return -1;
}

/* Retain ordinary TLS/transport configuration but never a stale private
 * launch context. Compose all application-owned env entries before fork. */
static char **worker_env(char *owner, char *root, char *board, char *workspace) {
    size_t count = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 5, sizeof(*env));
    if (!env) return NULL;
    size_t n = 0;
    for (size_t i = 0; i < count; i++) {
        if (!strncmp(environ[i], "TERM_LLM_CHILD", sizeof("TERM_LLM_CHILD") - 1) ||
            !strncmp(environ[i], "TERM_LLM_SWARM_", sizeof("TERM_LLM_SWARM_") - 1)) continue;
        env[n++] = environ[i];
    }
    env[n++] = owner;
    env[n++] = root;
    env[n++] = board;
    if (workspace) env[n] = workspace;
    return env;
}

static void worker_exec(pid_t owner, int input, int output, int quiet, int board,
                        int workspace, char **env) {
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 || getppid() != owner || setsid() < 0 ||
        dup2(input, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
        dup2(quiet, STDERR_FILENO) < 0)
        _exit(EXEC_FAILED);
    if (board >= 0) {
        if (dup2(board, BOARD_FD) < 0) _exit(EXEC_FAILED);
    } else {
        close(BOARD_FD);
    }
    if (workspace >= 0 && dup2(workspace, WORKSPACE_FD) < 0) _exit(EXEC_FAILED);
    if (close_range(workspace >= 0 ? FIRST_TEMP_FD : WORKSPACE_FD, UINT_MAX, 0) < 0)
        _exit(EXEC_FAILED);

    struct sigaction defaults = {.sa_handler = SIG_DFL};
    sigemptyset(&defaults.sa_mask);
    for (int sig = 1; sig < NSIG; sig++) {
        if (sig == SIGKILL || sig == SIGSTOP) continue;
        /* glibc reserves some signals below SIGRTMIN. */
        if (sigaction(sig, &defaults, NULL) < 0 && errno != EINVAL) _exit(EXEC_FAILED);
    }
    if (sigprocmask(SIG_SETMASK, &defaults.sa_mask, NULL) < 0) _exit(EXEC_FAILED);

    char *const argv[] = {"term-llm", "__swarm-member", NULL};
    execve("/proc/self/exe", argv, env);
    _exit(EXEC_FAILED);
}

size_t sw_proc_spawn(unsigned index, const uint8_t *job, size_t len, int board_fd,
                     uint8_t *out, size_t cap) {
    if (!active || broken || index >= SLOT_COUNT || slots[index].pid ||
        !job || !len || len > JOB_MAX || memchr(job, 0, len) || !out || !cap)
        return launch_error(out, cap);

    int input = -1, quiet = -1, board = -1, pipefd[2] = {-1, -1};
    char owner_env[64], root_env[sizeof(SW_ROOT) + ROOT_MAX];
    char workspace_env[sizeof(SW_WORKSPACE_ROOT) + PATH_MAX];
    char **env = NULL;
    pid_t owner = getpid(), pid = -1;
    snprintf(owner_env, sizeof owner_env, SW_OWNER "=%ld", (long)owner);
    snprintf(root_env, sizeof root_env, SW_ROOT "=%s", parent_root);
    if (workspace_fd >= 0) {
        if (board_fd < 0 || !lt_child_root_valid(workspace_fd, parent_workspace_root))
            goto done;
        snprintf(workspace_env, sizeof workspace_env, SW_WORKSPACE_ROOT "=%s", parent_workspace_root);
    }
    env = worker_env(owner_env, root_env, board_fd >= 0 ? SW_BOARD "=1" : SW_BOARD "=0",
                     workspace_fd >= 0 ? workspace_env : NULL);
    if (!env || (input = job_input(job, len)) < 0 ||
        (quiet = raise_fd(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW))) < 0 ||
        pipe2(pipefd, O_CLOEXEC) < 0)
        goto done;

    pipefd[0] = raise_fd(pipefd[0]);
    pipefd[1] = raise_fd(pipefd[1]);
    if (pipefd[0] < 0 || pipefd[1] < 0 || fcntl(pipefd[0], F_SETFL, O_NONBLOCK) < 0) goto done;
    if (board_fd >= 0 && (board = fcntl(board_fd, F_DUPFD_CLOEXEC, FIRST_TEMP_FD)) < 0) goto done;

    /* Prevent a copied runtime handler from running before the child resets
     * its dispositions. This changes only the launcher's calling thread. */
    sigset_t all, previous;
    if (sigfillset(&all) < 0 || pthread_sigmask(SIG_BLOCK, &all, &previous) != 0) goto done;
    pid = fork();
    if (pid == 0) worker_exec(owner, input, pipefd[1], quiet, board, workspace_fd, env);
    if (pid > 0) {
        slots[index].pid = pid;
        slots[index].output = pipefd[0];
        pipefd[0] = -1;
    }
    if (pthread_sigmask(SIG_SETMASK, &previous, NULL) != 0) pid = -1;

done:
    if (input >= 0) close(input);
    if (quiet >= 0) close(quiet);
    if (board >= 0) close(board);
    if (pipefd[0] >= 0) close(pipefd[0]);
    if (pipefd[1] >= 0) close(pipefd[1]);
    free(env);
    if (pid < 0) return launch_error(out, cap);
    return sw_packet(true, NULL, 0, out, cap);
}

/* Nonblocking drain before waitpid: a full pipe must not prevent exit.
 * A one-byte overrun check admits exactly PACKET_MAX bytes at EOF. */
size_t sw_proc_poll(unsigned index, uint8_t *out, size_t cap) {
    if (!active || index >= SLOT_COUNT || slots[index].pid <= 0) return launch_error(out, cap);
    struct swarm_slot *slot = &slots[index];
    while (!slot->eof) {
        uint8_t extra;
        size_t available = sizeof slot->packet - slot->len;
        ssize_t n = read(slot->output, available ? slot->packet + slot->len : &extra,
                         available ? available : 1);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return sw_packet(true, NULL, 0, out, cap);
        if (n < 0 || (!available && n > 0)) {
            kill_slot(slot);
            (void)wait_slot(slot, NULL, 0);
            release_slot(slot);
            return sw_error(SW_MEMBER_ERROR, out, cap);
        }
        if (n > 0) {
            slot->len += (size_t)n;
        } else {
            close(slot->output);
            slot->eof = true;
        }
    }

    int status;
    pid_t result = wait_slot(slot, &status, WNOHANG);
    if (result == 0) return sw_packet(true, NULL, 0, out, cap);
    if (result < 0) {
        /* Never signal an ECHILD PID: if another waiter reaped it, the PID
         * can already belong to an unrelated process. */
        if (errno == ECHILD) release_slot(slot);
        return launch_error(out, cap);
    }

    if (!WIFEXITED(status) && !WIFSIGNALED(status)) return sw_packet(true, NULL, 0, out, cap);
    size_t reply = WIFEXITED(status) && !WEXITSTATUS(status) && slot->len
        ? sw_packet(true, slot->packet, slot->len, out, cap)
        : sw_error(SW_MEMBER_ERROR, out, cap);
    release_slot(slot);
    return reply;
}

static bool descriptor_target(int fd, const char *name, bool exact) {
    char path[32], target[96];
    snprintf(path, sizeof path, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, target, sizeof target - 1);
    if (n < 0 || n == (ssize_t)sizeof target - 1) return false;
    target[n] = '\0';
    return exact ? !strcmp(target, name) : !strncmp(target, name, strlen(name));
}

static bool descriptor_shape(int fd, struct stat *st, int access) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & (O_ACCMODE | O_NONBLOCK | O_PATH)) == access && fstat(fd, st) == 0;
}

static bool has_seals(int fd, int required, int forbidden) {
    int seals = fcntl(fd, F_GET_SEALS);
    return seals >= 0 && (seals & required) == required && !(seals & forbidden);
}

bool sw_proc_child_check(bool *board_enabled) {
    if (!board_enabled || checked || active || lt_child_mode() != 0) return false;
    const char *owner = getenv(SW_OWNER), *root = getenv(SW_ROOT), *board = getenv(SW_BOARD);
    if (!owner || !root || !board || (strcmp(board, "0") && strcmp(board, "1")) ||
        strnlen(root, sizeof checked_root) >= sizeof checked_root || !img_valid_root(root))
        return false;

    pid_t pid = getpid(), parent = getppid();
    char expected[32];
    snprintf(expected, sizeof expected, "%ld", (long)parent);
    int deathsig = 0;
    if (parent <= 0 || strcmp(expected, owner) || getsid(0) != pid || getpgrp() != pid ||
        prctl(PR_GET_PDEATHSIG, &deathsig) < 0 || deathsig != SIGKILL)
        return false;

    struct stat st;
    if (!descriptor_shape(STDIN_FILENO, &st, O_RDWR) || !S_ISREG(st.st_mode) ||
        st.st_size <= 0 || st.st_size > JOB_MAX || lseek(STDIN_FILENO, 0, SEEK_CUR) != 0 ||
        !descriptor_target(STDIN_FILENO, "/memfd:" SW_JOB_NAME " (deleted)", true) ||
        !has_seals(STDIN_FILENO, INPUT_SEALS, 0) ||
        !descriptor_shape(STDOUT_FILENO, &st, O_WRONLY) || !S_ISFIFO(st.st_mode) ||
        !descriptor_target(STDOUT_FILENO, "pipe:[", false) ||
        !descriptor_shape(STDERR_FILENO, &st, O_WRONLY) || !S_ISCHR(st.st_mode) ||
        major(st.st_rdev) != 1 || minor(st.st_rdev) != 3)
        return false;

    bool enabled = *board == '1';
    if (enabled) {
        if (!descriptor_shape(BOARD_FD, &st, O_RDWR) || !S_ISREG(st.st_mode) ||
            st.st_size <= 0 || !descriptor_target(BOARD_FD, "/memfd:term-swarm-board (deleted)", true) ||
            !has_seals(BOARD_FD, SIZE_SEALS, F_SEAL_WRITE))
            return false;
    }
    const char *workspace = getenv(SW_WORKSPACE_ROOT);
    if (workspace && (!enabled || strnlen(workspace, sizeof checked_workspace_root) >= sizeof checked_workspace_root ||
        !lt_child_root_valid(WORKSPACE_FD, workspace) || fcntl(WORKSPACE_FD, F_SETFD, FD_CLOEXEC) < 0))
        return false;
    if (getppid() != parent) return false;
    if (workspace) memcpy(checked_workspace_root, workspace, strlen(workspace) + 1);
    memcpy(checked_root, root, strlen(root) + 1);
    checked = true;
    *board_enabled = enabled;
    return true;
}

const char *sw_proc_workspace_root(void) {
    return checked && checked_workspace_root[0] ? checked_workspace_root : NULL;
}

bool sw_proc_root_match(const char *root) {
    return checked && root && strcmp(root, checked_root) == 0;
}
