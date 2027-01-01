#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/swarm/native.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/agentrun/builder/copy.h"
#include "internal/tools/agentrun/builder/team.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/tools/local_tools.h"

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
#ifndef __APPLE__
#include <sys/sysmacros.h>
#endif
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
    ROOT_MAX = 2048, BOARD_FD = 3, WORKSPACE_FD = 4, FIRST_TEMP_FD = BACKGROUND_STEER_FD + 1,
    SIZE_SEALS = F_SEAL_SEAL | F_SEAL_GROW | F_SEAL_SHRINK,
    INPUT_SEALS = SIZE_SEALS | F_SEAL_WRITE,
    EXEC_FAILED = 127,
};

struct swarm_slot {
    pid_t pid;
    int output;
    size_t len;
    bool eof, build_started, build_done, bad_packet;
    build_copy *copy;
    int evidence_fd;
    uint8_t packet[PACKET_MAX];
};

struct sw_proc_team {
    size_t count;
    int workspace;
    char root[ROOT_MAX], workspace_root[PATH_MAX];
    struct swarm_slot slots[];
};

extern int img_valid_root(const char *root);
static struct swarm_slot slots[SLOT_COUNT];
static bool active, broken, checked;
static struct sigaction saved_pipe;
static char parent_root[ROOT_MAX], checked_root[ROOT_MAX];
static char parent_workspace_root[PATH_MAX], checked_workspace_root[PATH_MAX];
static int workspace_fd = -1;
static bool parent_build;
static char parent_test[257];

/* A tracked PID is still our child (possibly a zombie), so its PID and group
 * cannot be recycled. Kill the PID as well: setsid may not have run yet. */
static void signal_slot(const struct swarm_slot *slot, int signal) {
    if (slot->pid <= 0) return;
    (void)kill(-slot->pid, signal);
    (void)kill(slot->pid, signal);
}

static void kill_slot(const struct swarm_slot *slot) { signal_slot(slot, SIGKILL); }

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
    slot->bad_packet = false;
}

static void release_build(struct swarm_slot *slot) {
    if (slot->evidence_fd >= 0) close(slot->evidence_fd);
    slot->evidence_fd = -1;
    build_copy_free(slot->copy);
    slot->copy = NULL;
    slot->build_done = false;
}

static void drain_slots(void) {
    for (unsigned i = 0; i < SLOT_COUNT; i++) kill_slot(&slots[i]);
    for (unsigned i = 0; i < SLOT_COUNT; i++) {
        if (slots[i].pid > 0) {
            (void)wait_slot(&slots[i], NULL, 0);
            release_slot(&slots[i]);
        }
        if (slots[i].copy) release_build(&slots[i]);
        slots[i].build_started = false;
    }
}

static bool sigchld_safe(void) {
    struct sigaction child;
    return sigaction(SIGCHLD, NULL, &child) == 0 && child.sa_handler == SIG_DFL &&
           !(child.sa_flags & SA_NOCLDWAIT);
}

/* The original path and descriptor were captured before consent. Never
 * reopen by name to repair a missing or replaced approved root. */
static int pin_workspace(int workspace, char *root, size_t cap) {
    const char *approved = workspace_read_root(workspace);
    if (!approved || strlen(approved) >= cap || !tool_child_root_valid(workspace, approved)) return -1;
    int pin = fcntl(workspace, F_DUPFD_CLOEXEC, FIRST_TEMP_FD);
    if (pin >= 0) memcpy(root, approved, strlen(approved) + 1);
    return pin;
}

size_t sw_proc_begin(const char *root, int workspace, uint8_t *out, size_t cap) {
    struct sigaction ignore = {.sa_handler = SIG_IGN};
    if (!out || !cap || active || checked || tool_child_mode() != 0 ||
        !root || strnlen(root, sizeof parent_root) >= sizeof parent_root || !img_valid_root(root))
        return sw_error(SW_LAUNCH_ERROR, out, cap);

    int pin = -1;
    if (workspace >= 0 && (pin = pin_workspace(workspace, parent_workspace_root,
                                               sizeof parent_workspace_root)) < 0)
        return sw_error("approved swarm workspace is unavailable", out, cap);

    /* A surrounding process must not auto-reap these tracked worker PIDs. */
    if (!sigchld_safe() || sigemptyset(&ignore.sa_mask) < 0 ||
        sigaction(SIGPIPE, &ignore, &saved_pipe) < 0) {
        if (pin >= 0) close(pin);
        explicit_bzero(parent_workspace_root, sizeof parent_workspace_root);
        return sw_error(SW_LAUNCH_ERROR, out, cap);
    }

    workspace_fd = pin;
    memcpy(parent_root, root, strlen(root) + 1);
    active = true;
    broken = false;
    return sw_packet(true, NULL, 0, out, cap);
}

size_t sw_proc_begin_build(const char *root, int workspace, const char *test,
                           uint8_t *out, size_t cap) {
    if (workspace < 0 || !build_team_test_valid(test))
        return sw_error("invalid approved builder scope", out, cap);
    size_t n = sw_proc_begin(root, workspace, out, cap);
    if (!n || out[0] != '+') return n;
    // Pin contents once before any worker starts, including a concurrent team.
    // Copy-time credential checks use the trusted parent configuration.
    char error[192];
    slots[0].evidence_fd = -1;
    if (!tool_child_root_valid(workspace_fd, parent_workspace_root)) {
        (void)sw_proc_stop(out, cap);
        return sw_error("approved builder workspace is unavailable", out, cap);
    }
    if (build_copy_create_at(workspace_fd, parent_workspace_root, &slots[0].copy, error, sizeof error) < 0) {
        (void)sw_proc_stop(out, cap);
        return sw_error(error, out, cap);
    }
    if (!tool_child_root_valid(workspace_fd, parent_workspace_root)) {
        (void)sw_proc_stop(out, cap);
        return sw_error("approved builder workspace changed during snapshot", out, cap);
    }
    close(workspace_fd);
    workspace_fd = -1;
    explicit_bzero(parent_workspace_root, sizeof parent_workspace_root);
    memcpy(parent_test, test, strlen(test) + 1);
    parent_build = true;
    return n;
}

void sw_proc_reap(void) {
    drain_slots();
    if (workspace_fd >= 0) close(workspace_fd);
    workspace_fd = -1;
    explicit_bzero(parent_workspace_root, sizeof parent_workspace_root);
    explicit_bzero(parent_test, sizeof parent_test);
    parent_build = false;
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
static char **worker_env(char *owner, char *root, char *board, char *workspace, char *test, bool steering) {
    size_t count = 0;
    while (environ[count]) count++;
    char **env = calloc(count + 7, sizeof(*env));
    if (!env) return NULL;
    size_t n = 0;
    for (size_t i = 0; i < count; i++) {
        if (!strncmp(environ[i], "TERM_LLM_CHILD", sizeof("TERM_LLM_CHILD") - 1) ||
            !strncmp(environ[i], "TERM_LLM_SWARM_", sizeof("TERM_LLM_SWARM_") - 1) ||
            !strncmp(environ[i], BACKGROUND_STEER_ENV "=", sizeof(BACKGROUND_STEER_ENV))) continue;
        // The builder broker needs only trusted proxy TLS/guard settings.
        // The separately sandboxed test receives none of these settings.
        if (test && strncmp(environ[i], "HOME=", 5) &&
            strncmp(environ[i], "XDG_CONFIG_HOME=", 16) &&
            strncmp(environ[i], "XDG_DATA_HOME=", 14) &&
            strncmp(environ[i], "XDG_STATE_HOME=", 15) &&
            strncmp(environ[i], "SSL_CERT_FILE=", 14) &&
            strncmp(environ[i], "SSL_CERT_DIR=", 13)) continue;
        env[n++] = environ[i];
    }
    env[n++] = owner;
    env[n++] = root;
    env[n++] = board;
    if (workspace) env[n++] = workspace;
    if (test) env[n++] = test;
    if (steering) env[n] = BACKGROUND_STEER_ENV "=1";
    return env;
}

static void worker_exec(pid_t owner, int input, int output, int quiet, int board,
                        int workspace, int evidence, int steer, char **env) {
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
    if (evidence >= 0 && dup2(evidence, BUILD_TEAM_EVIDENCE_FD) < 0) _exit(EXEC_FAILED);
    if (steer >= 0) {
        if (dup2(steer, BACKGROUND_STEER_FD) < 0) _exit(EXEC_FAILED);
        if (workspace < 0) close(WORKSPACE_FD);
        close(BUILD_TEAM_EVIDENCE_FD);
    }
    unsigned first_close = steer >= 0 ? FIRST_TEMP_FD : evidence >= 0 ? BACKGROUND_STEER_FD :
        workspace >= 0 ? BUILD_TEAM_EVIDENCE_FD : WORKSPACE_FD;
    if (close_range(first_close, UINT_MAX, 0) < 0) _exit(EXEC_FAILED);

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

/* Context-local spawn. No backend reset or signalling of other members on
 * failure; wrappers own the relevant batch's recovery policy. */
static bool spawn_slot(struct swarm_slot *slot, const uint8_t *job, size_t len,
                       const char *root, int board_fd, int member_workspace,
                       const char *workspace_root, const char *test, int steer_fd) {
    if (slot->pid || !job || !len || len > JOB_MAX || memchr(job, 0, len)) return false;
    int input = -1, quiet = -1, board = -1, steer = -1, pipefd[2] = {-1, -1};
    char owner_env[64], root_env[sizeof(SW_ROOT) + ROOT_MAX];
    char workspace_env[sizeof(SW_WORKSPACE_ROOT) + PATH_MAX];
    char test_env[sizeof(BUILD_TEAM_TEST_ENV) + sizeof parent_test];
    char **env = NULL;
    pid_t owner = getpid(), pid = -1;
    snprintf(owner_env, sizeof owner_env, SW_OWNER "=%ld", (long)owner);
    snprintf(root_env, sizeof root_env, SW_ROOT "=%s", root);
    if (test) snprintf(test_env, sizeof test_env, BUILD_TEAM_TEST_ENV "=%s", test);
    if (member_workspace >= 0) {
        if (!workspace_root || board_fd < 0 || !tool_child_root_valid(member_workspace, workspace_root) ||
            strlen(workspace_root) >= PATH_MAX) goto done;
        snprintf(workspace_env, sizeof workspace_env, SW_WORKSPACE_ROOT "=%s", workspace_root);
    }
    env = worker_env(owner_env, root_env, board_fd >= 0 ? SW_BOARD "=1" : SW_BOARD "=0",
                     member_workspace >= 0 ? workspace_env : NULL, test ? test_env : NULL, steer_fd >= 0);
    if (!env || (input = job_input(job, len)) < 0 ||
        (quiet = raise_fd(open("/dev/null", O_WRONLY | O_CLOEXEC | O_NOFOLLOW))) < 0 ||
        pipe2(pipefd, O_CLOEXEC) < 0)
        goto done;

    pipefd[0] = raise_fd(pipefd[0]);
    pipefd[1] = raise_fd(pipefd[1]);
    if (pipefd[0] < 0 || pipefd[1] < 0 || fcntl(pipefd[0], F_SETFL, O_NONBLOCK) < 0) goto done;
    if (board_fd >= 0 && (board = fcntl(board_fd, F_DUPFD_CLOEXEC, FIRST_TEMP_FD)) < 0) goto done;

    if (steer_fd >= 0 && (steer = fcntl(steer_fd, F_DUPFD_CLOEXEC, FIRST_TEMP_FD)) < 0) goto done;

    /* Prevent a copied runtime handler from running before the child resets
     * its dispositions. This changes only the launcher's calling thread. */
    sigset_t all, previous;
    if (sigfillset(&all) < 0 || pthread_sigmask(SIG_BLOCK, &all, &previous) != 0) goto done;
    pid = fork();
    if (pid == 0) worker_exec(owner, input, pipefd[1], quiet, board, member_workspace,
                              test ? slot->evidence_fd : -1, steer, env);
    if (pid > 0) {
        slot->pid = pid;
        slot->output = pipefd[0];
        pipefd[0] = -1;
    }
    if (pthread_sigmask(SIG_SETMASK, &previous, NULL) != 0) pid = -1;

done:
    if (steer >= 0) close(steer);
    if (input >= 0) close(input);
    if (quiet >= 0) close(quiet);
    if (board >= 0) close(board);
    if (pipefd[0] >= 0) close(pipefd[0]);
    if (pipefd[1] >= 0) close(pipefd[1]);
    free(env);
    return pid > 0;
}

size_t sw_proc_spawn(unsigned index, const uint8_t *job, size_t len, int board_fd,
                     uint8_t *out, size_t cap) {
    if (!active || broken || index >= SLOT_COUNT || slots[index].pid ||
        !job || !len || len > JOB_MAX || memchr(job, 0, len) || !out || !cap)
        return launch_error(out, cap);
    struct swarm_slot *slot = &slots[index];
    int workspace = workspace_fd;
    const char *workspace_root = parent_workspace_root;
    if (parent_build) {
        if (index >= BUILD_TEAM_MEMBER_MAX || slot->build_started || !slots[0].copy ||
            (index != 0 && !slots[0].build_started)) return launch_error(out, cap);
        if (index != 0) {
            char error[192];
            slot->evidence_fd = -1;
            if (build_copy_create(build_copy_baseline_fd(slots[0].copy), &slot->copy, error, sizeof error) < 0)
                return launch_error(out, cap);
        }
        if (!slot->copy || (slot->evidence_fd = raise_fd(build_team_evidence_create())) < 0)
            return launch_error(out, cap);
        workspace = raise_fd(fcntl(build_copy_workspace_fd(slot->copy), F_DUPFD_CLOEXEC, FIRST_TEMP_FD));
        if (workspace < 0) return launch_error(out, cap);
        workspace_root = build_copy_workspace(slot->copy);
    }
    bool spawned = spawn_slot(slot, job, len, parent_root, board_fd, workspace,
                              workspace_root, parent_build ? parent_test : NULL, -1);
    if (parent_build) {
        close(workspace);
        slot->build_started = spawned;
    }
    if (!spawned) return launch_error(out, cap);
    return sw_packet(true, NULL, 0, out, cap);
}

/* Nonblocking drain before waitpid: a full pipe must not prevent exit.
 * A one-byte overrun check admits exactly PACKET_MAX bytes at EOF. */
static enum sw_worker_state poll_slot(struct swarm_slot *slot, bool async) {
    while (!slot->eof) {
        uint8_t extra;
        size_t available = sizeof slot->packet - slot->len;
        ssize_t n = read(slot->output, available ? slot->packet + slot->len : &extra,
                         available ? available : 1);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            if (async) {
                siginfo_t info;
                if (waitid(P_PID, slot->pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0 && errno == ECHILD)
                    return SW_WORKER_LOST;
            }
            return SW_WORKER_PENDING;
        }
        if (n < 0 || (!available && n > 0)) {
            slot->bad_packet = true;
            if (async) {
                // Closing the reader unblocks a writer. It is still tracked
                // until the asynchronous owner observes exit or kills it.
                close(slot->output);
                slot->eof = true;
                break;
            }
            kill_slot(slot);
            (void)wait_slot(slot, NULL, 0);
            return SW_WORKER_FAILED;
        }
        if (n > 0) slot->len += (size_t)n;
        else {
            close(slot->output);
            slot->eof = true;
        }
    }
    int status;
    pid_t result = wait_slot(slot, &status, WNOHANG);
    if (result == 0) return SW_WORKER_PENDING;
    if (result < 0) return errno == ECHILD ? SW_WORKER_LOST : SW_WORKER_BROKEN;
    if (WIFSIGNALED(status)) return slot->bad_packet ? SW_WORKER_FAILED : SW_WORKER_INTERRUPTED;
    if (!WIFEXITED(status)) return SW_WORKER_PENDING;
    if (slot->bad_packet) return SW_WORKER_FAILED;
    if (WEXITSTATUS(status) || !slot->len) return async ? SW_WORKER_INTERRUPTED : SW_WORKER_FAILED;
    return SW_WORKER_DONE;
}

size_t sw_proc_poll(unsigned index, uint8_t *out, size_t cap) {
    if (!active || index >= SLOT_COUNT || slots[index].pid <= 0) return launch_error(out, cap);
    struct swarm_slot *slot = &slots[index];
    enum sw_worker_state state = poll_slot(slot, false);
    if (state == SW_WORKER_PENDING) return sw_packet(true, NULL, 0, out, cap);
    if (state == SW_WORKER_LOST || state == SW_WORKER_BROKEN) {
        /* Never signal an ECHILD PID: it may already belong to another process. */
        if (state == SW_WORKER_LOST) release_slot(slot);
        return launch_error(out, cap);
    }
    bool success = state == SW_WORKER_DONE;
    size_t reply = success ? sw_packet(true, slot->packet, slot->len, out, cap)
                           : sw_error(SW_MEMBER_ERROR, out, cap);
    release_slot(slot);
    if (slot->copy) {
        if (success && reply) slot->build_done = true;
        else release_build(slot);
    }
    return reply;
}

sw_proc_team *sw_proc_team_create(const char *root, int workspace, size_t count) {
    if (active || checked || tool_child_mode() != 0 || !sigchld_safe() || !count || count > SLOT_COUNT ||
        !root || strnlen(root, ROOT_MAX) >= ROOT_MAX || !img_valid_root(root)) return NULL;
    sw_proc_team *team = calloc(1, sizeof(*team) + count * sizeof(team->slots[0]));
    if (!team) return NULL;
    team->workspace = workspace < 0 ? -1 : pin_workspace(workspace, team->workspace_root,
                                                       sizeof team->workspace_root);
    if (workspace >= 0 && team->workspace < 0) { free(team); return NULL; }
    team->count = count;
    memcpy(team->root, root, strlen(root) + 1);
    return team;
}

/* The async owner retains any tracked PID until a terminal poll, including
 * the rare case where spawn partially succeeds. */
bool sw_proc_team_spawn(sw_proc_team *team, size_t index, const uint8_t *job, size_t len,
                        int board_fd, int steer_fd) {
    return team && index < team->count && board_fd >= 0 && steer_fd >= 0 &&
           spawn_slot(&team->slots[index], job, len, team->root, board_fd, team->workspace,
                      team->workspace_root, NULL, steer_fd);
}

bool sw_proc_team_tracked(const sw_proc_team *team, size_t index) {
    return team && index < team->count && team->slots[index].pid > 0;
}

void sw_proc_team_signal(sw_proc_team *team, size_t index, int signal) {
    if (!sw_proc_team_tracked(team, index)) return;
    struct swarm_slot *slot = &team->slots[index];
    siginfo_t info;
    int rc;
    do { rc = waitid(P_PID, slot->pid, &info, WEXITED | WNOHANG | WNOWAIT); }
    while (rc < 0 && errno == EINTR);
    if (rc == 0) signal_slot(slot, signal);
}

enum sw_worker_state sw_proc_team_poll(sw_proc_team *team, size_t index,
                                       uint8_t *packet, size_t cap, size_t *len) {
    *len = 0;
    if (!sw_proc_team_tracked(team, index)) return SW_WORKER_LOST;
    struct swarm_slot *slot = &team->slots[index];
    enum sw_worker_state state = poll_slot(slot, true);
    if (state == SW_WORKER_PENDING || state == SW_WORKER_BROKEN) return state;
    if (state == SW_WORKER_DONE) {
        if (slot->len <= cap) {
            *len = slot->len;
            memcpy(packet, slot->packet, slot->len);
        } else state = SW_WORKER_FAILED;
    }
    release_slot(slot);
    return state;
}

/* Called only after every tracked member has been drained. */
void sw_proc_team_free(sw_proc_team *team) {
    if (!team) return;
    if (team->workspace >= 0) close(team->workspace);
    free(team);
}

size_t sw_proc_patch_build(unsigned index, uint8_t *out, size_t cap) {
    if (!active || broken || !parent_build || index >= BUILD_TEAM_MEMBER_MAX ||
        slots[index].pid || !slots[index].copy || !slots[index].build_done)
        return sw_error("builder evidence unavailable", out, cap);
    struct swarm_slot *slot = &slots[index];
    size_t n = build_team_evidence(build_copy_baseline_fd(slot->copy), build_copy_workspace_fd(slot->copy),
                               slot->evidence_fd, out, cap);
    release_build(slot);
    return n;
}

#ifdef __APPLE__
/* A write seal leaves a read-only descriptor. */
#define JOB_ACCESS O_RDONLY
#define MEMFD_TARGET(name) name
#else
#define JOB_ACCESS O_RDWR
#define MEMFD_TARGET(name) "/memfd:" name " (deleted)"
#endif

static bool descriptor_target(int fd, const char *name, bool exact) {
#ifdef __APPLE__
    // Pipes have no name; the caller also checks the descriptor's type.
    return exact ? term_mac_memfd_named(fd, name) : true;
#else
    char path[32], target[96];
    snprintf(path, sizeof path, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, target, sizeof target - 1);
    if (n < 0 || n == (ssize_t)sizeof target - 1) return false;
    target[n] = '\0';
    return exact ? !strcmp(target, name) : !strncmp(target, name, strlen(name));
#endif
}

static bool null_device(const struct stat *st) {
#ifdef __APPLE__
    struct stat null;
    return stat("/dev/null", &null) == 0 && null.st_rdev == st->st_rdev;
#else
    return major(st->st_rdev) == 1 && minor(st->st_rdev) == 3;
#endif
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
    if (!board_enabled || checked || active || tool_child_mode() != 0) return false;
    const char *owner = getenv(SW_OWNER), *root = getenv(SW_ROOT), *board = getenv(SW_BOARD);
    if (!owner || !root || !board || (strcmp(board, "0") && strcmp(board, "1")) ||
        strnlen(root, sizeof checked_root) >= sizeof checked_root || !img_valid_root(root))
        return false;

    pid_t pid = getpid(), parent = getppid();
    char expected[32];
    snprintf(expected, sizeof expected, "%ld", (long)parent);
    if (parent <= 0 || strcmp(expected, owner) || getsid(0) != pid || getpgrp() != pid)
        return false;
#ifndef __APPLE__ /* the parent-death watchdog cannot be queried */
    int deathsig = 0;
    if (prctl(PR_GET_PDEATHSIG, &deathsig) < 0 || deathsig != SIGKILL)
        return false;
#endif

    struct stat st;
    if (!descriptor_shape(STDIN_FILENO, &st, JOB_ACCESS) || !S_ISREG(st.st_mode) ||
        st.st_size <= 0 || st.st_size > JOB_MAX || lseek(STDIN_FILENO, 0, SEEK_CUR) != 0 ||
        !descriptor_target(STDIN_FILENO, MEMFD_TARGET(SW_JOB_NAME), true) ||
        !has_seals(STDIN_FILENO, INPUT_SEALS, 0) ||
        !descriptor_shape(STDOUT_FILENO, &st, O_WRONLY) || !S_ISFIFO(st.st_mode) ||
        !descriptor_target(STDOUT_FILENO, "pipe:[", false) ||
        !descriptor_shape(STDERR_FILENO, &st, O_WRONLY) || !S_ISCHR(st.st_mode) ||
        !null_device(&st))
        return false;

    bool enabled = *board == '1';
    if (enabled) {
        if (!descriptor_shape(BOARD_FD, &st, O_RDWR) || !S_ISREG(st.st_mode) ||
            st.st_size <= 0 || !descriptor_target(BOARD_FD, MEMFD_TARGET("term-swarm-board"), true) ||
            !has_seals(BOARD_FD, SIZE_SEALS, F_SEAL_WRITE) ||
            fcntl(BOARD_FD, F_SETFD, FD_CLOEXEC) < 0)
            return false;
    }
    const char *workspace = getenv(SW_WORKSPACE_ROOT);
    if (workspace && (!enabled || strnlen(workspace, sizeof checked_workspace_root) >= sizeof checked_workspace_root ||
        !tool_child_root_valid(WORKSPACE_FD, workspace) || fcntl(WORKSPACE_FD, F_SETFD, FD_CLOEXEC) < 0))
        return false;
    const char *test = getenv(BUILD_TEAM_TEST_ENV);
    if (test) {
        struct stat input;
        if (!workspace || fstat(STDIN_FILENO, &input) < 0 ||
            !build_team_child_init(STDIN_FILENO, (size_t)input.st_size, BUILD_TEAM_EVIDENCE_FD, test))
            return false;
    }
    if (getenv(BACKGROUND_STEER_ENV) && (!enabled || test)) return false;
    if (!background_steer_child_attach() || getppid() != parent) return false;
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
