#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/workspace/read.h"
#include "internal/tools/agentrun/event.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/llm/providers/responses/responses.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef __APPLE__
#include <sys/eventfd.h>
#endif
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { SLOT_LIMIT = TOOL_AGENT_SLOT_LIMIT, OUTPUT_LIMIT = 8192, PROMPT_LIMIT = 32768, WAIT_LIMIT = 30 };
enum state { RUNNING, COMPLETED, FAILED, CANCELLED, INTERRUPTED, EMPTY };

struct agent {
    pid_t pid;
    int fd, progressfd;
    int anchor; // retained cwd identity, not a pipe owned by an active run
    enum state state, reaped_state;
    bool readable, cancel_requested, stopping, timed_out, truncated, collected, refused;
    struct timespec deadline, settled;
    // Advanced-only state; selector identifies this slot as an advanced worker handle.
    char *selector;
    background_steer *steer;
    enum background_event_mode notice;
    int readyfd;
    bool ready, retired;
    struct timespec startup_deadline, kill_deadline;
    int generation, read_ok, read_error;
    unsigned workspace; // retained ceiling; a continuation may only narrow it
    char id[32], job[32], run[32], label[305];
    char *name, *system, *cwd, *prompt;
    unsigned char output[OUTPUT_LIMIT];
    size_t len;
};

// The dispatcher owns this table. A single worker drains and reaps children
// even while the parent is busy with its provider or waiting on terminal input.
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed;
static pthread_t worker;
static int wake_fd = -1;
static bool worker_live, closing;
static struct agent agents[SLOT_LIMIT];
static size_t count;
static unsigned long long serial;
// One interactive spawn preview at a time. Never approve a replacement cwd
// while the user is looking at the original scope.
static int preview_fd = -1;
static json_t *preview_args;
static bool preview_continue;
static unsigned preview_readers;
static int preview_generation;
static char *preview_cwd;
static struct {
    json_t *args;
    int fd, generation;
    bool continuing, steering;
    unsigned readers;
    char *cwd;
} background_preview = { .fd = -1 };
static const char *const states[] = {"running", "completed", "failed", "cancelled", "interrupted"};
static json_t *background_row(const struct agent *a, bool output);
static void clear(struct agent *a);

static struct timespec now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t;
}

static bool reached(struct timespec a, struct timespec deadline) {
    return a.tv_sec > deadline.tv_sec ||
           (a.tv_sec == deadline.tv_sec && a.tv_nsec >= deadline.tv_nsec);
}

static void drop_fd(int *fd) {
    if (*fd >= 0) close(*fd);
    *fd = -1;
}

static void background_forget_preview(void) {
    drop_fd(&background_preview.fd);
    json_decref(background_preview.args);
    background_preview.args = NULL;
    free(background_preview.cwd);
    background_preview.cwd = NULL;
}

static void forget_preview(void) {
    drop_fd(&preview_fd);
    json_decref(preview_args);
    preview_args = NULL;
    free(preview_cwd);
    preview_cwd = NULL;
    preview_readers = 0;
    preview_generation = 0;
}

void tool_agent_forget(void) {
    pthread_mutex_lock(&lock);
    forget_preview();
    background_forget_preview();
    pthread_mutex_unlock(&lock);
}

// Each pipe gets an independent budget so one cannot starve the other, or
// prevent the worker from checking child deadlines and other slots.
static bool drain(struct agent *a, bool progress) {
    int *fd = progress ? &a->progressfd : &a->fd;
    unsigned char buf[4096];
    for (int i = 0; *fd >= 0 && i < 16; ++i) {
        ssize_t got = read(*fd, buf, sizeof(buf));
        if (got < 0 && errno == EINTR) continue;
        if (got < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return true;
        if (got <= 0) { drop_fd(fd); break; }
        if (progress) {
            for (ssize_t j = 0; j < got; ++j) {
                if (buf[j] == 'R' && a->read_ok < INT_MAX) ++a->read_ok;
                if (buf[j] == 'E' && a->read_error < INT_MAX) ++a->read_error;
            }
            continue;
        }
        size_t n = (size_t)got;
        if (n > OUTPUT_LIMIT - a->len) {
            n = OUTPUT_LIMIT - a->len;
            a->truncated = true;
        }
        memcpy(a->output + a->len, buf, n);
        a->len += n;
    }
    return *fd < 0;
}

static bool signal_group(pid_t pid, int sig) {
    if (kill(-pid, sig) == 0) return true;
    return errno == ESRCH && kill(pid, sig) == 0;
}

static struct timespec add_ms(struct timespec t, long ms) {
    t.tv_sec += ms / 1000;
    t.tv_nsec += (ms % 1000) * 1000000;
    if (t.tv_nsec >= 1000000000) {
        ++t.tv_sec;
        t.tv_nsec -= 1000000000;
    }
    return t;
}

static void stop(struct agent *a, struct timespec t, bool timeout) {
    if (a->stopping) {
        if (a->selector && reached(t, a->kill_deadline)) signal_group(a->pid, SIGKILL);
        return;
    }
    if (signal_group(a->pid, a->selector ? SIGTERM : SIGKILL)) {
        a->stopping = true;
        a->timed_out = timeout;
        if (a->selector) {
            a->kill_deadline = add_ms(t, 500);
            background_steer_seal(a->steer);
        }
    }
}

static void background_startup(struct agent *a) {
    char ack = 0;
    ssize_t n;
    do { n = read(a->readyfd, &ack, 1); } while (n < 0 && errno == EINTR);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
    a->ready = n == 1 && ack == (a->workspace ? 'R' : 'N');
    drop_fd(&a->readyfd);
}

static void reap(struct agent *a, struct timespec t) {
    siginfo_t si = {0};
    // Observe without reaping so the group ID cannot be reused before cleanup.
    if (waitid(P_PID, (id_t)a->pid, &si, WEXITED | WNOHANG | WNOWAIT) == 0) {
        if (!si.si_pid) {
            if (closing || a->cancel_requested) stop(a, t, false);
            else if (reached(t, a->deadline) ||
                     (a->selector && !a->ready && reached(t, a->startup_deadline))) stop(a, t, true);
            return;
        }
        signal_group(a->pid, SIGKILL);
        pid_t reaped = waitpid(a->pid, NULL, WNOHANG);
        if (reaped != a->pid && !(reaped < 0 && errno == ECHILD)) return;
        if (a->selector && a->readyfd >= 0) background_startup(a);
        // A refusal exit code is not an interrupted provider connection.
        a->refused = (a->workspace || a->selector) && si.si_code == CLD_EXITED && si.si_status == 77;
        if (a->selector) {
            if (a->ready && si.si_code == CLD_EXITED && si.si_status == 0) a->reaped_state = COMPLETED;
            else if (a->stopping && !a->timed_out) a->reaped_state = CANCELLED;
            // Private worker exit 78 marks an incomplete/dropped
            // transport, distinct from deterministic provider/tool errors.
            else if (a->timed_out || si.si_code != CLD_EXITED || si.si_status == 78)
                a->reaped_state = INTERRUPTED;
            else a->reaped_state = FAILED;
        } else {
            if (si.si_code == CLD_EXITED && si.si_status == 0) a->reaped_state = COMPLETED;
            else if (a->stopping && !a->timed_out && si.si_code == CLD_KILLED && si.si_status == SIGKILL)
                a->reaped_state = CANCELLED;
            else a->reaped_state = FAILED;
            if (si.si_code != CLD_KILLED || si.si_status != SIGKILL) a->timed_out = false;
        }
    } else if (errno == ECHILD) {
        a->reaped_state = a->selector ? INTERRUPTED : FAILED;
    } else {
        return;
    }
    a->pid = 0;
}

static void service(struct agent *a, struct timespec t) {
    if (a->selector && a->readyfd >= 0) background_startup(a);
    if (a->pid > 0) reap(a, t);
    bool output_done = drain(a, false);
    bool progress_done = drain(a, true);
    if (a->pid > 0 || !output_done || !progress_done) return;
    // The reaped leader cannot write further; a former group member holding a
    // writer open must not delay publication after the buffered bytes drain.
    drop_fd(&a->fd);
    drop_fd(&a->progressfd);
    a->settled = now();
    a->state = a->reaped_state;
    if (a->selector) {
        drop_fd(&a->readyfd);
        background_steer_seal(a->steer);
        static const enum background_event_status statuses[] = {
            [COMPLETED] = BACKGROUND_EVENT_COMPLETED, [FAILED] = BACKGROUND_EVENT_FAILED,
            [CANCELLED] = BACKGROUND_EVENT_CANCELLED, [INTERRUPTED] = BACKGROUND_EVENT_INTERRUPTED,
        };
        if (a->notice != BACKGROUND_EVENT_NONE) {
            json_t *receipt = background_row(a, true);
            char *encoded = receipt ? json_dumps(receipt, JSON_COMPACT) : NULL;
            background_event_finish(a->id, (uint64_t)a->generation, statuses[a->state], encoded);
            free(encoded);
            json_decref(receipt);
        }
    }
    if (a->retired) clear(a);
    pthread_cond_broadcast(&changed);
}

static int wait_changed(const struct timespec *end) {
#ifdef __APPLE__
    return pthread_cond_clockwait(&changed, &lock, CLOCK_MONOTONIC, end);
#else
    return pthread_cond_timedwait(&changed, &lock, end);
#endif
}

static void wake_worker(void) {
#ifdef __APPLE__
    term_mac_event_notify(wake_fd);
#else
    const uint64_t one = 1;
    ssize_t n;
    do { n = write(wake_fd, &one, sizeof(one)); } while (n < 0 && errno == EINTR);
#endif
}

static void *pump(void *unused) {
    (void)unused;
    struct pollfd fds[3 * SLOT_LIMIT + 1];
    pthread_mutex_lock(&lock);
    for (;;) {
        size_t n = 1;
        bool active = false;
        struct timespec t = now();
        uint64_t pending;
#ifdef __APPLE__
        term_mac_event_consume(wake_fd);
#else
        (void)read(wake_fd, &pending, sizeof(pending));
#endif
        fds[0] = (struct pollfd){ .fd = wake_fd, .events = POLLIN };
        for (size_t i = 0; i < count; ++i) {
            struct agent *a = &agents[i];
            if (a->state != RUNNING) continue;
            service(a, t);
            if (a->state != RUNNING) continue;
            active = true;
            if (a->fd >= 0) fds[n++] = (struct pollfd){ .fd = a->fd, .events = POLLIN };
            if (a->selector && a->readyfd >= 0) fds[n++] = (struct pollfd){ .fd = a->readyfd, .events = POLLIN };
            if (a->progressfd >= 0) fds[n++] = (struct pollfd){ .fd = a->progressfd, .events = POLLIN };
        }
        if (closing && !active) break;
        // The timeout also catches child exit when a descendant holds the pipe.
        pthread_mutex_unlock(&lock);
        (void)poll(fds, n, active ? 50 : -1);
        pthread_mutex_lock(&lock);
    }
    pthread_mutex_unlock(&lock);
    return NULL;
}

static bool start_worker(void) {
    if (worker_live) return true;
    pthread_condattr_t attr;
    if (pthread_condattr_init(&attr) != 0) return false;
#ifdef __APPLE__
    int rc = 0; // wait_changed() names the clock instead
#else
    int rc = pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
#endif
    if (!rc) rc = pthread_cond_init(&changed, &attr);
    pthread_condattr_destroy(&attr);
    if (rc) return false;
#ifdef __APPLE__
    wake_fd = term_mac_event();
#else
    wake_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
#endif
    if (wake_fd < 0 || pthread_create(&worker, NULL, pump, NULL) != 0) {
        if (wake_fd >= 0) close(wake_fd);
        wake_fd = -1;
        pthread_cond_destroy(&changed);
        return false;
    }
    worker_live = true;
    return true;
}

static const char *text(json_t *o, bool nullable, size_t limit) {
    if ((!o || json_is_null(o)) && nullable) return "";
    if (!json_is_string(o) || json_string_length(o) > limit ||
        memchr(json_string_value(o), 0, json_string_length(o))) return NULL;
    return json_string_value(o);
}

static int seconds(json_t *o, int fallback, int min) {
    if (!o || json_is_null(o)) return fallback;
    if (!json_is_integer(o) || json_integer_value(o) < min || json_integer_value(o) > 3600) return -1;
    return (int)json_integer_value(o);
}

static const char *label_arg(json_t *args) {
    const char *label = text(json_object_get(args, "label"), true, 304);
    if (!label) return NULL;
    size_t chars = 0;
    for (const unsigned char *p = (const unsigned char *)label; *p; ++p) {
        if (*p < 0x20 || *p == 0x7f) return NULL;
        if ((*p & 0xc0) != 0x80 && ++chars > 76) return NULL;
    }
    return label;
}

static char *directory(const char *path, const char **err) {
    char *cwd = tool_path(*path ? path : ".", false, false, err);
    struct stat st;
    if (cwd && (stat(cwd, &st) || !S_ISDIR(st.st_mode))) {
        free(cwd);
        *err = "agent cwd must be an existing scoped directory";
        return NULL;
    }
    return cwd;
}

static int pin_scope(const char *path, bool readable, char **cwd, const char **err) {
    if (readable) return tool_child_pin(path, cwd, err);
    *cwd = directory(path, err);
    if (!*cwd) return -1;
    int fd = open(*cwd, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        free(*cwd);
        *cwd = NULL;
        *err = "cannot pin local agent cwd";
    }
    return fd;
}

static int verify_scope(const struct agent *a, const char **err) {
    if (a->workspace) {
        if (tool_child_root_valid(a->anchor, a->cwd)) {
            int fd = fcntl(a->anchor, F_DUPFD_CLOEXEC, 0);
            if (fd >= 0) return fd;
        }
        *err = "local agent workspace changed or could not be verified";
        return -1;
    }
    char *cwd = NULL;
    int fd = pin_scope(a->cwd, a->readable, &cwd, err);
    if (fd < 0) return -1;
    struct stat old, current;
    bool same = !strcmp(cwd, a->cwd) && (a->readable ? tool_child_same_directory(fd, a->anchor) :
        fstat(fd, &current) == 0 && fstat(a->anchor, &old) == 0 &&
        current.st_dev == old.st_dev && current.st_ino == old.st_ino);
    free(cwd);
    if (same) return fd;
    close(fd);
    *err = "local agent cwd changed since the original launch";
    return -1;
}

static void clear(struct agent *a) {
    drop_fd(&a->fd);
    drop_fd(&a->progressfd);
    drop_fd(&a->anchor);
    free(a->name);
    free(a->system);
    free(a->cwd);
    free(a->prompt);
    if (a->selector) {
        drop_fd(&a->readyfd);
        background_steer_destroy(a->steer);
        free(a->selector);
    }
    *a = (struct agent){ .state = EMPTY, .fd = -1, .progressfd = -1, .anchor = -1, .readyfd = -1 };
}

// The table is locked for launch/continue, so two callers cannot both use
// the last slot. Count runs, not retained receipts or reused agent IDs.
static size_t live_count(void) {
    size_t active = 0;
    for (size_t i = 0; i < count; ++i)
        if (agents[i].state == RUNNING) ++active;
    return active;
}

bool tool_agents_idle(void) {
    pthread_mutex_lock(&lock);
    bool idle = live_count() == 0;
    pthread_mutex_unlock(&lock);
    return idle;
}

static json_t *allowed_agents; // set only while the host is opened
static unsigned parallel_limit;

bool tool_agents_limit(json_t *names, unsigned parallel) {
    json_decref(allowed_agents);
    allowed_agents = names && json_array_size(names) ? json_deep_copy(names) : NULL;
    parallel_limit = parallel;
    return !names || !json_array_size(names) || allowed_agents;
}

static bool agent_allowed(const char *name, const char **err) {
    static char message[192];
    size_t i;
    json_t *entry;
    if (!allowed_agents) return true;
    json_array_foreach(allowed_agents, i, entry) {
        const char *allowed = json_string_value(entry);
        if (allowed && !strcmp(allowed, name)) return true;
    }
    snprintf(message, sizeof message, "agent '%.128s' is not in the allowed list", name);
    *err = message;
    return false;
}

bool tool_agent_permitted(json_t *args, const char **err) {
    const char *name = json_string_value(json_object_get(args, "agent_name"));
    return !allowed_agents || agent_allowed(name ? name : "", err);
}

static bool cap_available(unsigned cap, const char **err) {
    if ((!cap || live_count() < cap) && (!parallel_limit || live_count() < parallel_limit)) return true;
    *err = "local agent parallel limit reached";
    return false;
}

static bool launch(struct agent *a, const char *prompt, int timeout, int rootfd, unsigned spawn_cap,
                   unsigned workspace, const char **err) {
    if (!cap_available(spawn_cap, err)) return false;
    if (a->generation == INT_MAX || serial == ULLONG_MAX) {
        *err = "local agent generation limit reached";
        return false;
    }
    if (!start_worker()) { *err = "cannot start agent output worker"; return false; }
    int fd = -1, progressfd = -1;
    bool readable = false;
    // The ordinary child validates its profile, transport and tools before
    // acknowledging startup. Until then the previous receipt is untouched.
    pid_t pid = a->system ? tool_child(prompt, a->system, a->cwd, &fd, err) :
                           tool_child_agent(prompt, a->name, a->cwd, rootfd, spawn_cap != 0, workspace, &fd, &progressfd, &readable, err);
    if (pid <= 0) return false;
    a->readable = readable;
    a->workspace = workspace;
    a->pid = pid;
    a->fd = fd;
    a->progressfd = progressfd;
    a->state = RUNNING;
    a->deadline = now();
    a->deadline.tv_sec += timeout;
    a->cancel_requested = a->stopping = a->timed_out = a->truncated = a->collected = a->refused = false;
    a->len = 0;
    a->read_ok = a->read_error = 0;
    ++a->generation;
    snprintf(a->run, sizeof(a->run), "run-%llu", ++serial);
    wake_worker();
    return true;
}

// Child stdout/stderr may contain malformed UTF-8 or terminal control bytes.
static void safe_output(const struct agent *a, char out[OUTPUT_LIMIT + 1]) {
    size_t end = 0;
    for (size_t i = 0; i < a->len;) {
        unsigned char c = a->output[i];
        if (c < 0x80) {
            if ((c >= 0x20 && c != 0x7f) || c == '\n' || c == '\t') out[end++] = (char)c;
            ++i;
            continue;
        }
        size_t n = c >= 0xc2 && c <= 0xdf ? 2 : c >= 0xe0 && c <= 0xef ? 3 :
                   c >= 0xf0 && c <= 0xf4 ? 4 : 0;
        if (!n || n > a->len - i) { ++i; continue; }
        unsigned char next = a->output[i + 1];
        bool valid = !((c == 0xe0 && next < 0xa0) || (c == 0xed && next >= 0xa0) ||
                       (c == 0xf0 && next < 0x90) || (c == 0xf4 && next >= 0x90));
        for (size_t j = 1; j < n; ++j) if ((a->output[i+j] & 0xc0) != 0x80) valid = false;
        if (!valid) { ++i; continue; }
        if (!(c == 0xc2 && next <= 0x9f)) {
            memcpy(out + end, a->output + i, n);
            end += n;
        }
        i += n;
    }
    out[end] = '\0';
}

static json_t *row(const struct agent *a, bool output) {
    char buf[OUTPUT_LIMIT + 1] = "";
    if (output && (a->state == COMPLETED || (*a->job && a->state != RUNNING))) safe_output(a, buf);
    json_t *result = json_pack("{s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:b,s:b,s:b}",
                               "agent_id", a->id, "job_id", a->job, "run_id", a->run,
                               "agent_name", a->name, "label", a->label,
                               "status", states[a->state], "output", buf,
                               "truncated", a->truncated, "timed_out", a->timed_out,
                               "resumable", !*a->job && a->state != RUNNING);
    if (!result || *a->job) return result;
    if (json_object_set_new(result, "run_generation", json_integer(a->generation)) < 0 ||
        json_object_set_new(result, "read_ok", json_integer(a->read_ok)) < 0 ||
        json_object_set_new(result, "read_error", json_integer(a->read_error)) < 0 ||
        (output && a->state == FAILED && json_object_set_new(result, "error", json_string(
            a->refused ? "provider refused" : a->timed_out ? "local child execution deadline exceeded" : "local child failed")) < 0)) {
        json_decref(result);
        return NULL;
    }
    return result;
}

static void wait_until(struct agent **targets, size_t n, int wait, bool any, bool fail_fast) {
    if (!wait) return;
    struct timespec end = now();
    end.tv_sec += wait;
    for (;;) {
        size_t active = 0;
        for (size_t i = 0; i < n; ++i) {
            const struct agent *a = targets[i];
            if (a->state == RUNNING) ++active;
            else if ((any && !a->collected) || (fail_fast && a->state != COMPLETED)) return;
        }
        if (!active || wait_changed(&end) != 0) return;
    }
}

// Advanced worker identities are not addressable by legacy controls, including legacy
// list/wait-based automation that only understands the build contracts.
static struct agent *lookup(const char *id, const char *kind) {
    if (!id || !*id) return NULL;
    for (size_t i = 0; i < count; ++i) {
        struct agent *a = &agents[i];
        if (a->state == EMPTY || a->selector) continue;
        const char *key = !strcmp(kind, "agent_ids") ? (*a->job ? "" : a->id) :
                          !strcmp(kind, "run_ids") ? (*a->job ? a->run : "") :
                          !strcmp(kind, "job_ids") ? a->job : a->id;
        if (!strcmp(id, key)) return a;
    }
    return NULL;
}

static bool targets_add(json_t *ids, const char *kind, struct agent **targets, size_t *n) {
    if (!json_is_array(ids) || !json_array_size(ids) || json_array_size(ids) > SLOT_LIMIT) return false;
    size_t i;
    json_t *v;
    json_array_foreach(ids, i, v) {
        struct agent *a = lookup(text(v, false, 31), kind);
        if (!a) return false;
        bool duplicate = false;
        for (size_t j = 0; j < *n; ++j) if (targets[j] == a) duplicate = true;
        if (duplicate && !strcmp(kind, "agent_ids")) return false;
        if (duplicate) continue;
        if (*n == SLOT_LIMIT) return false;
        targets[(*n)++] = a;
    }
    return true;
}

struct spawn_args {
    const char *name, *prompt, *cwd, *model, *label;
    int timeout, wait;
    bool readable, workspace;
};

static bool parse_spawn(json_t *args, bool job, bool child_read, unsigned spawn_cap, unsigned workspace,
                        struct spawn_args *s, const char **err) {
    s->name = text(json_object_get(args, "agent_name"), false, 128);
    s->prompt = text(json_object_get(args, "prompt"), false, PROMPT_LIMIT);
    s->cwd = text(json_object_get(args, "cwd"), true, 4095);
    s->model = text(json_object_get(args, "model"), true, 256);
    s->label = label_arg(args);
    s->timeout = seconds(json_object_get(args, "timeout"), job ? 3600 : 300, job ? 10 : 0);
    int default_wait = s->timeout > 0 ? s->timeout : 300;
    json_t *cwd = json_object_get(args, "cwd");
    s->workspace = spawn_cap && workspace && cwd;
    if (spawn_cap) {
        if (job || child_read || json_object_get(args, "model") || (cwd && (!s->workspace || !json_is_string(cwd))) ||
            json_object_get(args, "notify_when_done") || (json_object_get(args, "timeout") && s->timeout > TOOL_CHAT_AGENT_DEADLINE)) {
            *err = "unsupported delegated agent spawn arguments";
            return false;
        }
        if (!json_object_get(args, "timeout") || !s->timeout) s->timeout = TOOL_CHAT_AGENT_DEADLINE;
        default_wait = s->timeout < TOOL_CHAT_AGENT_WAIT_LIMIT ? s->timeout : TOOL_CHAT_AGENT_WAIT_LIMIT;
    }
    s->wait = job ? 0 : seconds(json_object_get(args, "wait"), default_wait, 0);
    if (!s->name || !*s->name || !s->prompt || !*s->prompt || !s->cwd || !s->model ||
        !s->label || s->timeout < 0 || s->wait < 0 || (spawn_cap && s->wait > TOOL_CHAT_AGENT_WAIT_LIMIT)) {
        *err = "invalid agent spawn arguments";
        return false;
    }
    if (*s->model && (!tool_provider || strcmp(s->model, tool_provider))) {
        *err = "local agents only support the parent provider and model";
        return false;
    }
    if (!job && json_is_true(json_object_get(args, "notify_when_done"))) {
        *err = "local agents do not support completion notifications";
        return false;
    }
    s->readable = !job && child_read && s->cwd[strspn(s->cwd, " \t\r\n\v\f")] != '\0';
    return true;
}

static struct agent *free_slot(const char **err) {
    for (size_t i = 0; i < count; ++i)
        if (agents[i].state == EMPTY) return &agents[i];
    if (count < SLOT_LIMIT) return &agents[count];
    *err = "local agent table is full";
    return NULL;
}

static json_t *spawn(json_t *args, bool job, bool child_read, unsigned spawn_cap,
                     unsigned workspace, const char **err) {
    struct spawn_args s;
    if (!parse_spawn(args, job, child_read, spawn_cap, workspace, &s, err)) return NULL;
    if (!tool_agent_permitted(args, err)) return NULL;
    struct agent *a = free_slot(err);
    if (!a) return NULL;
    *a = (struct agent){ .fd = -1, .progressfd = -1, .anchor = -1, .readable = s.readable };
    a->name = strdup(s.name);
    a->prompt = strdup(s.prompt);
    if (!a->name || !a->prompt) { *err = "cannot allocate local agent"; goto fail; }
    if (job) {
        a->system = tool_profile(s.name, err);
        if (!a->system) goto fail;
        a->cwd = directory(s.cwd, err);
        if (!a->cwd) goto fail;
    } else {
        if (s.workspace && (!preview_readers || (preview_readers & ~workspace))) {
            *err = "missing approved child workspace readers";
            goto fail;
        }
        a->anchor = s.workspace ? workspace_pin(s.cwd, &a->cwd, err) :
                                  pin_scope(s.cwd, s.readable, &a->cwd, err);
        if (a->anchor < 0) goto fail;
        if ((s.readable || spawn_cap) && (preview_fd < 0 || !json_equal(args, preview_args) ||
                           !tool_child_same_directory(a->anchor, preview_fd) ||
                           (s.workspace && (!preview_cwd || strcmp(a->cwd, preview_cwd) ||
                                             !tool_child_root_valid(preview_fd, preview_cwd))))) {
            *err = "child read scope changed since the approval preview";
            goto fail;
        }
    }
    memcpy(a->label, s.label, strlen(s.label) + 1);
    if (!launch(a, s.prompt, job || spawn_cap ? s.timeout : 3600, s.readable || s.workspace ? a->anchor : -1,
                spawn_cap, s.workspace ? preview_readers : 0, err)) goto fail;
    snprintf(a->id, sizeof(a->id), "agent-%llu", serial);
    if (job) snprintf(a->job, sizeof(a->job), "job-%llu", serial);
    if (a == &agents[count]) ++count;
    wait_until(&a, 1, s.wait, false, false);
    return row(a, true);
fail:
    clear(a);
    return NULL;
}

static bool can_resume(const struct agent *a, bool child_read, const char **err) {
    if (*a->job || a->state == RUNNING) {
        *err = "only stopped local agents can resume; live steering is unsupported";
        return false;
    }
    if (a->readable && !a->workspace && !child_read) {
        *err = "the original local child read scope is no longer enabled";
        return false;
    }
    return true;
}

struct resume_args {
    const char *next, *label;
    int wait;
};

static bool parse_resume(json_t *args, unsigned spawn_cap, struct resume_args *s, const char **err) {
    s->next = text(json_object_get(args, "instructions"), true, PROMPT_LIMIT);
    s->label = label_arg(args);
    s->wait = seconds(json_object_get(args, "wait"), spawn_cap ? TOOL_CHAT_AGENT_WAIT_LIMIT : 300, 0);
    if (!s->next || !s->label || s->wait < 0 || json_is_true(json_object_get(args, "force")) ||
        (spawn_cap && (json_object_get(args, "force") || s->wait > TOOL_CHAT_AGENT_WAIT_LIMIT))) {
        *err = "invalid or unsupported continuation arguments";
        return false;
    }
    if (!*s->next) s->next = "Continue the previous assignment.";
    return true;
}

static json_t *resume(json_t *args, struct agent *a, bool child_read, unsigned spawn_cap,
                      unsigned workspace, const char **err) {
    struct resume_args s;
    if (!can_resume(a, child_read, err) || !parse_resume(args, spawn_cap, &s, err)) return NULL;
    if (a->workspace && (!preview_readers || (preview_readers & ~(workspace & a->workspace)) ||
                         a->generation != preview_generation || preview_fd < 0 || !preview_cwd ||
                         strcmp(a->cwd, preview_cwd) || !tool_child_same_directory(a->anchor, preview_fd))) {
        *err = "local agent workspace changed since the approval preview";
        return NULL;
    }
    int fd = verify_scope(a, err);
    if (fd < 0) return NULL;
    char *prompt = NULL, *saved = strdup(s.next);
    char previous[OUTPUT_LIMIT + 1] = "";
    if (a->state == COMPLETED) safe_output(a, previous);
    if (!saved || asprintf(&prompt, "Previous assignment:\n%s\n\nPrevious child output:\n%s\n\nNew instructions:\n%s",
                           a->prompt, previous, s.next) < 0) {
        close(fd);
        free(saved);
        *err = "cannot allocate continuation prompt"; return NULL;
    }
    bool launched = launch(a, prompt, spawn_cap ? TOOL_CHAT_AGENT_DEADLINE : 3600,
                           a->readable ? fd : -1, spawn_cap, a->workspace ? preview_readers : 0, err);
    close(fd);
    free(prompt);
    if (!launched) { free(saved); return NULL; }
    free(a->prompt);
    a->prompt = saved;
    if (json_is_string(json_object_get(args, "label"))) memcpy(a->label, s.label, strlen(s.label) + 1);
    wait_until(&a, 1, s.wait, false, false);
    return row(a, true);
}

static json_t *collect(json_t *args, bool jobs, const char **err) {
    struct agent *targets[SLOT_LIMIT];
    size_t n = 0;
    bool peek = false, any = false, fail_fast = false;
    int wait = WAIT_LIMIT;
    if (jobs) {
        json_t *runs = json_object_get(args, "run_ids"), *ids = json_object_get(args, "job_ids");
        if ((runs && !targets_add(runs, "run_ids", targets, &n)) ||
            (ids && !targets_add(ids, "job_ids", targets, &n)) || !n) {
            *err = "wait_for_jobs requires known local run_ids or job_ids"; return NULL;
        }
        // The worker drains continuously; the Go polling interval is not needed here.
    } else {
        const char *mode = text(json_object_get(args, "mode"), true, 8);
        const char *when = text(json_object_get(args, "return_when"), true, 3);
        wait = seconds(json_object_get(args, "max_wait"), WAIT_LIMIT, 0);
        if (!mode || (*mode && strcmp(mode, "collect") && strcmp(mode, "peek")) ||
            !when || (*when && strcmp(when, "all") && strcmp(when, "any")) || wait < 0) {
            *err = "invalid local wait arguments; durable watch is unsupported"; return NULL;
        }
        if (!targets_add(json_object_get(args, "agent_ids"), "agent_ids", targets, &n)) {
            *err = "wait_agent requires distinct known local agent_ids"; return NULL;
        }
        peek = !strcmp(mode, "peek");
        any = !strcmp(when, "any");
        fail_fast = !any && json_is_true(json_object_get(args, "fail_fast"));
    }
    if (!peek) wait_until(targets, n, wait > WAIT_LIMIT ? WAIT_LIMIT : wait, any, fail_fast);
    struct agent *picked = NULL;
    if (any && !peek) {
        for (size_t i = 0; i < n; ++i) {
            struct agent *a = targets[i];
            if (a->state != RUNNING && !a->collected &&
                (!picked || !reached(a->settled, picked->settled))) picked = a;
        }
    }
    json_t *rows = json_array();
    if (!rows) return NULL;
    for (size_t i = 0; i < n; ++i) {
        struct agent *a = targets[i];
        bool include = !peek && (!any || a == picked);
        if (json_array_append_new(rows, row(a, include)) < 0) { json_decref(rows); return NULL; }
    }
    if (picked) picked->collected = true;
    else if (!peek && !any) for (size_t i = 0; i < n; ++i)
        if (targets[i]->state != RUNNING) targets[i]->collected = true;
    return rows;
}

static json_t *list(json_t *args, const char **err) {
    const char *filter = text(json_object_get(args, "status"), true, 32);
    if (!filter) { *err = "invalid agent status filter"; return NULL; }
    json_t *rows = json_array();
    if (!rows) return NULL;
    for (size_t i = 0; i < count; ++i) {
        struct agent *a = &agents[i];
        if (a->state == EMPTY || a->selector || *a->job ||
            (*filter && strcmp(filter, "all") && strcmp(filter, states[a->state]))) continue;
        if (json_array_append_new(rows, row(a, false)) < 0) { json_decref(rows); return NULL; }
    }
    return rows;
}

char *tool_agent_name(const char *name, json_t *args, unsigned spawn_cap, unsigned workspace, const char **err) {
    char *result = NULL;
    pthread_mutex_lock(&lock);
    if (!cap_available(spawn_cap, err)) goto done;
    const char *profile = NULL;
    if (!strcmp(name, "continue_agent")) {
        struct agent *a = lookup(text(json_object_get(args, "agent_id"), false, 31), "agent_id");
        struct resume_args s;
        if (!a) *err = "unknown local agent_id";
        else if (can_resume(a, false, err) && parse_resume(args, spawn_cap, &s, err)) profile = a->name;
    } else {
        struct spawn_args s;
        if (parse_spawn(args, false, false, spawn_cap, workspace, &s, err)) profile = s.name;
    }
    if (profile && !(result = strdup(profile))) *err = "cannot allocate agent name";
 done:
    pthread_mutex_unlock(&lock);
    return result;
}

// Read the parent/retained ceiling for trusted profile resolution. The exact
// effective set is checked again and pinned when creating the approval note.
char *tool_agent_scope(const char *name, json_t *args, unsigned spawn_cap, unsigned workspace, const char **err) {
    char *result = NULL;
    pthread_mutex_lock(&lock);
    if (!cap_available(spawn_cap, err)) goto done;
    unsigned available = 0;
    if (!strcmp(name, "continue_agent")) {
        struct agent *a = lookup(text(json_object_get(args, "agent_id"), false, 31), "agent_id");
        struct resume_args s;
        if (!a) { *err = "unknown local agent_id"; goto done; }
        if (!can_resume(a, false, err) || !parse_resume(args, spawn_cap, &s, err)) goto done;
        available = workspace & a->workspace;
        if (a->workspace && !available) { *err = "the original workspace scope is no longer enabled"; goto done; }
    } else {
        struct spawn_args s;
        if (!parse_spawn(args, false, false, spawn_cap, workspace, &s, err)) goto done;
        if (s.workspace) available = workspace;
    }
    result = strdup(tool_workspace_csv(available));
 done:
    pthread_mutex_unlock(&lock);
    return result;
}

static char *workspace_note(const char *cwd, unsigned readers, const char **err) {
    char *note = NULL;
    json_t *str = json_string(cwd);
    char *path = str ? json_dumps(str, JSON_ENCODE_ANY | JSON_ENSURE_ASCII) : NULL;
    json_decref(str);
    if (path) {
        // JSON escapes C0 and Unicode; reject DEL if present as a literal.
        if (!strchr(path, '\177') && asprintf(&note,
            "Read-only workspace %s. Tools: %s. The child uses the pinned parent model and may send workspace contents to the selected provider. No extra roots.",
            path, tool_workspace_csv(readers)) < 0) note = NULL;
        free(path);
    }
    if (!note) *err = "cannot display a safe child workspace approval";
    return note;
}

char *tool_agent_note(const char *name, json_t *args, bool child_read, unsigned spawn_cap,
                    unsigned workspace, unsigned readers, const char **err) {
    bool continued = !strcmp(name, "continue_agent"), readable = false;
    int fd = -1, generation = 0;
    unsigned available = 0;
    char *cwd = NULL, *note = NULL;
    pthread_mutex_lock(&lock);
    forget_preview();
    if (!cap_available(spawn_cap, err)) goto done;
    if (continued) {
        struct agent *a = lookup(text(json_object_get(args, "agent_id"), false, 31), "agent_id");
        struct resume_args s;
        if (!a) *err = "unknown local agent_id";
        else if (can_resume(a, child_read, err) && parse_resume(args, spawn_cap, &s, err)) {
            readable = a->readable;
            if (a->workspace) {
                available = a->workspace & workspace;
                if (!available) { *err = "the original workspace scope is no longer enabled"; goto done; }
                cwd = strdup(a->cwd);
                if (!cwd) { *err = "cannot allocate child workspace path"; goto done; }
                generation = a->generation;
            }
            fd = verify_scope(a, err);
        }
    } else {
        struct spawn_args s;
        if (parse_spawn(args, false, child_read, spawn_cap, workspace, &s, err)) {
            readable = s.readable;
            if (s.workspace) available = workspace;
            fd = s.workspace ? workspace_pin(s.cwd, &cwd, err) : pin_scope(s.cwd, readable, &cwd, err);
            if (fd >= 0 && !s.workspace && (readable || spawn_cap)) {
                preview_fd = fd;
                preview_args = json_incref(args);
            }
        }
    }
    if (fd >= 0 && (available || readers)) {
        if (!readers || (readers & ~available)) {
            *err = "child workspace requires an effective approved reader set";
            if (fd != preview_fd) close(fd);
            fd = -1;
            forget_preview();
            goto done;
        }
        note = workspace_note(cwd, readers, err);
        if (!note) { close(fd); fd = -1; goto done; }
        preview_fd = fd;
        preview_readers = readers;
        preview_generation = generation;
        preview_cwd = cwd;
        cwd = NULL;
    }
    if (fd >= 0 && spawn_cap) {
        if (!preview_args) preview_args = json_incref(args);
        preview_continue = continued;
    }
 done:
    free(cwd);
    if (fd >= 0 && fd != preview_fd) close(fd);
    pthread_mutex_unlock(&lock);
    if (fd < 0) return NULL;
    if (note) return note;
    if (spawn_cap) return strdup("Tools: none. Uses the pinned parent model; no workspace or extra roots.");
    const char *legacy_note = readable ? (continued ?
        "At most read_file under the original cwd; no extra roots. The child may send those bytes to the same provider." :
        "At most read_file under the explicit cwd in Arguments; no extra roots. The child may send those bytes to the same provider.") :
        (continued ? "Tools: none. Original cwd, no extra roots. The child uses the same provider." :
        "Tools: none. Uses the cwd in Arguments or the parent cwd; no extra roots. The child uses the same provider.");
    return strdup(legacy_note);
}

char *tool_agents(const char *name, json_t *args, bool child_read, unsigned spawn_cap, unsigned workspace, const char **err) {
    if (!name || !json_is_object(args)) { *err = "invalid agent tool arguments"; return NULL; }
    *err = "cannot encode agent result";
    pthread_mutex_lock(&lock);
    json_t *result = NULL;
    bool spawning = !strcmp(name, "spawn_agent"), continuing = !strcmp(name, "continue_agent");
    if (spawn_cap && (spawning || continuing) &&
        (!preview_args || !json_equal(args, preview_args) || preview_continue != continuing)) {
        forget_preview();
        *err = "delegated agent launch requires its exact terminal approval preview";
    } else if (spawning) {
        result = spawn(args, false, child_read, spawn_cap, workspace, err);
        forget_preview();
    }
    else if (!strcmp(name, "queue_agent")) result = spawn(args, true, false, 0, 0, err);
    else if (!strcmp(name, "wait_agent")) result = collect(args, false, err);
    else if (!strcmp(name, "wait_for_jobs")) result = collect(args, true, err);
    else if (!strcmp(name, "list_agents")) result = list(args, err);
    else if (!strcmp(name, "continue_agent") || !strcmp(name, "cancel_agent")) {
        struct agent *a = lookup(text(json_object_get(args, "agent_id"), false, 31), "agent_id");
        if (!a) *err = "unknown local agent_id";
        else if (continuing) result = resume(args, a, child_read, spawn_cap, workspace, err);
        else {
            if (a->pid > 0) { a->cancel_requested = true; wake_worker(); }
            wait_until(&a, 1, 1, false, false);
            result = row(a, true);
        }
    } else *err = "unknown local agent tool";
    if (continuing && spawn_cap) forget_preview();
    pthread_mutex_unlock(&lock);
    char *out = result ? json_dumps(result, JSON_COMPACT) : NULL;
    json_decref(result);
    if (out) *err = NULL;
    return out;
}

void tool_agents_close(void) {
    tool_agents_limit(NULL, 0);
    pthread_mutex_lock(&lock);
    forget_preview();
    background_forget_preview();
    if (!worker_live) { pthread_mutex_unlock(&lock); return; }
    closing = true;
    wake_worker();
    pthread_mutex_unlock(&lock);
    pthread_join(worker, NULL);
    pthread_mutex_lock(&lock);
    for (size_t i = 0; i < count; ++i) clear(&agents[i]);
    count = 0;
    worker_live = closing = false;
    close(wake_fd);
    wake_fd = -1;
    pthread_cond_destroy(&changed);
    pthread_mutex_unlock(&lock);
}

// Advanced dispatch is separate from legacy JSON shape/approval handling but shares the same
// bounded run table and output/reap monitor. Advanced calls cannot use legacy
// IDs to access a slot, nor reinterpret a rejected legacy override as opt-in.
static json_t *background_row(const struct agent *a, bool output) {
    char body[OUTPUT_LIMIT + 1] = "";
    if (output && a->state == COMPLETED) {
        safe_output(a, body);
        // Drop the single CLI line terminator, not any truncated payload byte.
        size_t len = strlen(body);
        if (!a->truncated && len && body[len-1] == '\n') body[len-1] = '\0';
    }
    const char *status = a->state == RUNNING && a->cancel_requested ? "cancelling" : states[a->state];
    const char *error = "";
    if (a->state == FAILED) error = a->refused ? "provider refused" :
        a->ready ? "background agent failed" : "background agent startup validation failed";
    if (a->state == INTERRUPTED) error = a->timed_out ? "background agent execution deadline exceeded" :
        "background agent interrupted; use explicit new instructions to continue";
    uint64_t queued, ack;
    background_steer_state(a->steer, &queued, &ack);
    return json_pack("{s:s,s:i,s:s,s:s,s:s,s:s,s:s,s:s,s:b,s:i,s:i,s:I,s:I}",
        "handle", a->id, "generation", a->generation, "run_id", a->run, "status", status,
        "agent", a->name, "model", a->selector, "output", body, "error", error,
        "truncated", a->truncated, "read_ok", a->read_ok, "read_error", a->read_error,
        "steer_queued", (json_int_t)queued, "steer_applied", (json_int_t)ack);
}

static struct agent *background_lookup(json_t *args, const char **err) {
    const char *id = text(json_object_get(args, "handle"), false, 31);
    json_t *gen = json_object_get(args, "generation");
    json_int_t generation = json_integer_value(gen);
    if (!id || !*id || !json_is_integer(gen) || generation < 1 || generation > INT_MAX) {
        *err = "expected a background agent handle and positive generation";
        return NULL;
    }
    for (size_t i = 0; i < count; ++i) {
        struct agent *a = &agents[i];
        if (!a->selector || a->retired || strcmp(a->id, id)) continue;
        if (a->generation == generation) return a;
        *err = "stale background agent generation";
        return NULL;
    }
    *err = "unknown background agent handle";
    return NULL;
}

static bool background_keys(json_t *args, const char *const *keys, size_t n) {
    const char *key;
    json_t *value;
    json_object_foreach(args, key, value) {
        size_t i = 0;
        while (i < n && strcmp(key, keys[i])) ++i;
        if (i == n) return false;
    }
    return true;
}
#define BACKGROUND_KEYS(args, ...) background_keys((args), (const char *const[]){__VA_ARGS__}, \
                                  sizeof((const char *const[]){__VA_ARGS__}) / sizeof(const char *))

static bool background_nonblank(const char *value) {
    return value && value[strspn(value, " \t\r\n\v\f")] != '\0';
}

static bool background_exact_selector(const char *selector) {
    if (!selector || strncmp(selector, "chatgpt:", 8)) return false;
    json_t *decoded = gpt_model(selector + 8, NULL);
    bool valid = json_is_string(json_object_get(json_object_get(decoded, "reasoning"), "effort"));
    json_decref(decoded);
    return valid;
}

static bool background_launch(struct agent *a, const char *prompt, unsigned cap, unsigned readers, const char **err) {
    if (!cap_available(cap, err)) return false;
    if (a->generation == INT_MAX || serial == ULLONG_MAX) {
        *err = "background agent generation limit reached";
        return false;
    }
    if (!start_worker()) { *err = "cannot start agent output worker"; return false; }
    int steerfd = -1;
    background_steer *steer = background_steer_create(&steerfd);
    if (!steer) { *err = "cannot allocate child steering channel"; return false; }
    unsigned long long run = ++serial;
    if (!a->generation) snprintf(a->id, sizeof(a->id), "agent-%llu", run);
    uint64_t generation = (uint64_t)a->generation + 1;
    if (!background_event_begin(a->id, generation, a->notice)) {
        close(steerfd);
        background_steer_destroy(steer);
        *err = "background completion queue is full";
        return false;
    }
    int fd, progressfd, readyfd;
    pid_t pid = background_child_launch(prompt, a->name, a->cwd, background_preview.fd, readers, a->selector, steerfd,
                               &fd, &progressfd, &readyfd, err);
    close(steerfd);
    if (pid <= 0) {
        background_event_suppress(a->id, generation);
        background_steer_destroy(steer);
        return false;
    }
    background_steer_destroy(a->steer);
    a->steer = steer;
    a->workspace = readers;
    a->readable = readers != 0;
    a->pid = pid;
    a->fd = fd;
    a->progressfd = progressfd;
    a->readyfd = readyfd;
    a->state = RUNNING;
    struct timespec t = now();
    a->startup_deadline = add_ms(t, 5000);
    a->deadline = add_ms(t, TOOL_CHAT_AGENT_DEADLINE * 1000);
    a->ready = a->cancel_requested = a->stopping = a->timed_out = a->truncated = a->refused = false;
    a->len = 0;
    a->read_ok = a->read_error = 0;
    a->generation = (int)generation;
    snprintf(a->run, sizeof(a->run), "run-%llu", run);
    wake_worker();
    return true;
}

// Scope and model are derived from trusted state. The full assignment text is
// already displayed as the approval's Arguments; only print extra context.
static char *background_note(const char *cwd, const char *model, unsigned readers,
                     enum background_event_mode notice, bool steering, const char **err) {
    char *note = NULL;
    json_t *value = json_string(cwd);
    char *path = value ? json_dumps(value, JSON_ENCODE_ANY | JSON_ENSURE_ASCII) : NULL;
    json_decref(value);
    if (path && !strchr(path, '\177') && asprintf(&note,
            "%s. Route: %s. Cwd: %s. Tools: %s.%s\nCompletion: %s.",
            steering ? "Queue one instruction for the running generation's next safe point" :
                       "Start a background worker with the exact pinned ChatGPT model and effort",
            model, path, readers ? tool_workspace_csv(readers) : "none",
            readers ? " The worker may send approved workspace data to ChatGPT; no extra roots." : " No workspace access.",
            notice == BACKGROUND_EVENT_CONTINUE ? "notify and automatically continue the parent when idle" : "notify only") < 0) note = NULL;
    free(path);
    if (!note) *err = "cannot display a safe background agent approval";
    return note;
}

static char *background_prepare(const char *op, json_t *args, struct agent *a, const char *name,
                        const char *model, const char *cwd, unsigned available, unsigned readers,
                        enum background_event_mode notice, const char **err) {
    if (!strcmp(op, "name")) return strdup(name);
    if (!strcmp(op, "model")) return strdup(model);
    if (!strcmp(op, "scope")) return strdup(tool_workspace_csv(available));
    bool steering = a && a->state == RUNNING;
    if (steering && (a->cancel_requested || background_steer_state(a->steer, NULL, NULL))) {
        *err = "background agent is not accepting steering";
        return NULL;
    }
    if (!steering && ((readers & ~available) || (!!readers != !!available))) {
        *err = "background workspace requires an effective approved reader set";
        return NULL;
    }
    char *absolute = NULL;
    int fd = -1;
    if (!steering) {
        if (a) {
            fd = verify_scope(a, err);
            if (fd >= 0) absolute = strdup(a->cwd);
        } else {
            fd = available ? workspace_pin(cwd, &absolute, err) : pin_scope("", false, &absolute, err);
        }
        if (fd < 0 || !absolute) {
            if (fd >= 0) { close(fd); *err = "cannot allocate background scope"; }
            free(absolute);
            return NULL;
        }
    }
    char *note = background_note(steering ? a->cwd : absolute, model, steering ? a->workspace : readers,
                         notice, steering, err);
    json_t *copy = note ? json_deep_copy(args) : NULL;
    if (!copy) {
        if (note) *err = "cannot allocate background approval preview";
        if (fd >= 0) close(fd);
        free(absolute);
        free(note);
        return NULL;
    }
    background_preview.args = copy;
    background_preview.fd = fd;
    background_preview.cwd = absolute;
    background_preview.generation = a ? a->generation : 0;
    background_preview.continuing = a != NULL;
    background_preview.steering = steering;
    background_preview.readers = readers;
    return note;
}

static json_t *background_start(const char *name, const char *prompt, const char *model, const char *cwd, unsigned cap,
                        unsigned workspace, enum background_event_mode notice, const char **err) {
    struct agent *a = free_slot(err);
    if (!a) return NULL;
    *a = (struct agent){ .state = EMPTY, .fd = -1, .progressfd = -1, .anchor = -1, .readyfd = -1, .notice = notice };
    a->name = strdup(name);
    a->selector = strdup(model);
    a->anchor = workspace ? workspace_pin(cwd, &a->cwd, err) : pin_scope("", false, &a->cwd, err);
    if (a->anchor < 0) goto fail;
    if (!a->name || !a->selector) { *err = "cannot allocate background agent"; goto fail; }
    if (!background_preview.cwd || strcmp(a->cwd, background_preview.cwd) || !tool_child_same_directory(a->anchor, background_preview.fd) ||
        (workspace && !tool_child_root_valid(background_preview.fd, background_preview.cwd))) {
        *err = "background agent cwd changed since approval preview";
        goto fail;
    }
    if (!background_launch(a, prompt, cap, background_preview.readers, err)) goto fail;
    if (a == &agents[count]) ++count;
    return background_row(a, true);
fail:
    clear(a);
    return NULL;
}

static json_t *background_continue(struct agent *a, const char *prompt, unsigned cap, const char **err) {
    if (background_preview.generation != a->generation || background_preview.steering != (a->state == RUNNING)) {
        *err = "background agent changed since continuation approval; check its current status";
        return NULL;
    }
    if (background_preview.steering) {
        if (a->cancel_requested) { *err = "background agent is cancelling"; return NULL; }
        uint64_t seq;
        int queued = background_steer_submit(a->steer, (const uint8_t *)prompt, strlen(prompt), &seq);
        if (queued != 1) {
            *err = queued == 0 ? "a steering instruction is already pending" : "background agent is not accepting steering";
            return NULL;
        }
        json_t *row = background_row(a, false);
        if (!row || json_object_set_new(row, "steering", json_string("queued")) ||
                    json_object_set_new(row, "steer_sequence", json_integer((json_int_t)seq))) {
            json_decref(row);
            return NULL;
        }
        return row;
    }
    int fd = verify_scope(a, err);
    if (fd < 0) return NULL;
    bool same = background_preview.cwd && !strcmp(a->cwd, background_preview.cwd) && tool_child_same_directory(fd, background_preview.fd);
    close(fd);
    if (!same) { *err = "background agent cwd changed since continuation approval"; return NULL; }
    // A stopped generation does not have a live conversation to resume. Safe
    // context is the last complete output only. Never replay the old prompt,
    // tool requests, unapplied steering, or partial output after interruption.
    char *framed = NULL;
    if (a->state == COMPLETED) {
        char previous[OUTPUT_LIMIT + 1];
        safe_output(a, previous);
        if (*previous && asprintf(&framed, "Previous completed worker response (context only):\n%s\n\nNew instructions:\n%s",
                                  previous, prompt) < 0) {
            *err = "cannot allocate background continuation prompt";
            return NULL;
        }
    }
    bool launched = background_launch(a, framed ? framed : prompt, cap, background_preview.readers, err);
    free(framed);
    return launched ? background_row(a, true) : NULL;
}

char *background_agent_tool(const char *op, const char *name, json_t *args, unsigned cap, unsigned workspace,
                    unsigned readers, const char **err) {
    *err = "invalid background agent arguments";
    if (!op || !name || !json_is_object(args) || !cap || cap > SLOT_LIMIT || tool_child_mode() != 0 ||
        !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO) ||
        !tool_provider || strncmp(tool_provider, "chatgpt:", 8) || !tool_base || strncmp(tool_base, "chatgpt:/", 9) ||
        !tool_proxy || !*tool_proxy || !tool_workspace_csv(workspace) || !tool_workspace_csv(readers)) return NULL;
    bool spawn = !strcmp(name, "spawn_agent"), resume = !strcmp(name, "continue_agent");
    bool wait = !strcmp(name, "wait_agent"), cancel = !strcmp(name, "cancel_agent");
    bool note = !strcmp(op, "note"), approved = !strcmp(op, "confirmed");
    bool prep = note || !strcmp(op, "name") || !strcmp(op, "model") || !strcmp(op, "scope");
    bool claim = !strcmp(op, "collect"); // nonblocking terminal claim after a cooperative host wait
    bool call = !strcmp(op, "call");
    if (!(spawn || resume ? prep || approved : wait ? call || claim : cancel && call)) return NULL;
    char *result = NULL;
    json_t *receipt = NULL;
    pthread_mutex_lock(&lock);
    if (note) background_forget_preview();
    if (closing) { *err = "background agents are shutting down"; goto done; }
    struct agent *a = spawn ? NULL : background_lookup(args, err);
    if (!spawn && !a) goto done;
    if (wait || cancel) {
        json_t *budget = json_object_get(args, "wait");
        int ticks = seconds(budget, 0, 0);
        if ((wait && (!BACKGROUND_KEYS(args, "handle", "generation", "wait") || (budget && json_is_null(budget)) ||
                      ticks < 0 || ticks > TOOL_CHAT_AGENT_WAIT_LIMIT)) ||
            (cancel && !BACKGROUND_KEYS(args, "handle", "generation"))) goto done;
        if (cancel && a->state == RUNNING && a->pid > 0) {
            a->cancel_requested = true;
            background_steer_seal(a->steer);
            background_event_suppress(a->id, (uint64_t)a->generation);
            wake_worker();
        }
        if (wait && !claim && a->state == RUNNING) wait_until(&a, 1, ticks, false, false);
        if (a->retired || a->state == EMPTY || (uint64_t)a->generation != (uint64_t)tool_int(args, "generation", 0)) {
            *err = "background agent changed while waiting";
            goto done;
        }
        *err = "cannot encode background agent status";
        receipt = background_row(a, true);
        if (receipt && wait && (ticks > 0 || claim) && a->state != RUNNING)
            background_event_suppress(a->id, (uint64_t)a->generation);
        goto done;
    }
    const char *prompt = text(json_object_get(args, "prompt"), false,
        a && a->state == RUNNING ? BACKGROUND_STEER_LIMIT : PROMPT_LIMIT);
    if (!background_nonblank(prompt)) goto done;
    const char *agent_name, *model, *cwd = "";
    unsigned available;
    enum background_event_mode notice;
    if (spawn) {
        json_t *path = json_object_get(args, "cwd"), *wake = json_object_get(args, "wake");
        agent_name = text(json_object_get(args, "agent_name"), false, 128);
        model = text(json_object_get(args, "model"), false, 264);
        cwd = path ? text(path, false, 4095) : "";
        if (!BACKGROUND_KEYS(args, "agent_name", "prompt", "model", "background", "cwd", "wake") ||
            !json_is_true(json_object_get(args, "background")) || !background_nonblank(agent_name) || !background_exact_selector(model) ||
            (wake && !json_is_boolean(wake)) || (path && (!background_nonblank(cwd) || !workspace))) goto done;
        available = path ? workspace : 0;
        notice = json_is_true(wake) ? BACKGROUND_EVENT_CONTINUE : BACKGROUND_EVENT_NOTICE;
    } else {
        if (!BACKGROUND_KEYS(args, "handle", "generation", "prompt")) goto done;
        // Check both preview and confirmation under the slot lock. A parent
        // tool round can race a completion before the editor gets its turn.
        if (a->state != RUNNING && background_event_outstanding(a->id, (uint64_t)a->generation)) {
            *err = "collect the current generation with wait_agent or await its completion notice before continuing";
            goto done;
        }
        agent_name = a->name;
        model = a->selector;
        available = workspace & a->workspace;
        if (a->workspace && !available) { *err = "the original workspace scope is no longer enabled"; goto done; }
        notice = a->notice;
    }
    if (prep) {
        if ((spawn || (a && a->state != RUNNING)) && !cap_available(cap, err)) goto done;
        result = background_prepare(op, args, a, agent_name, model, cwd, available, readers, notice, err);
        goto done;
    }
    if (!background_preview.args || !json_equal(args, background_preview.args) || background_preview.continuing != resume ||
        (background_preview.readers & ~available) || (!background_preview.steering && (!!background_preview.readers != !!available))) {
        *err = "background agent requires its exact terminal approval preview";
        goto done;
    }
    *err = "cannot encode background agent result; check status before retrying";
    receipt = spawn ? background_start(agent_name, prompt, model, cwd, cap, available, notice, err) :
                      background_continue(a, prompt, cap, err);
done:
    if (approved) background_forget_preview();
    pthread_mutex_unlock(&lock);
    if (receipt) result = json_dumps(receipt, JSON_COMPACT);
    json_decref(receipt);
    if (result) *err = NULL;
    return result;
}

void background_agent_reset(void) {
    pthread_mutex_lock(&lock);
    background_forget_preview();
    for (size_t i = 0; i < count; ++i) {
        struct agent *a = &agents[i];
        if (!a->selector) continue;
        background_event_suppress(a->id, (uint64_t)a->generation);
        if (a->state == RUNNING) {
            // Disarm notifications synchronously; let the existing monitor
            // retire the cancelling process without blocking editor reset.
            a->notice = BACKGROUND_EVENT_NONE;
            a->retired = a->cancel_requested = true;
            background_steer_seal(a->steer);
            wake_worker();
        } else {
            clear(a);
        }
    }
    pthread_mutex_unlock(&lock);
}
