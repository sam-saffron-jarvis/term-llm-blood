#define _GNU_SOURCE
#include "lt.h"
#include "b1_read.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { SLOT_LIMIT = LT_AGENT_SLOT_LIMIT, OUTPUT_LIMIT = 8192, PROMPT_LIMIT = 32768, WAIT_LIMIT = 30 };
enum state { RUNNING, COMPLETED, FAILED, CANCELLED };

struct agent {
    pid_t pid;
    int fd, progressfd;
    int anchor; // retained cwd identity, not a pipe owned by an active run
    enum state state, reaped_state;
    bool readable, cancel_requested, stopping, timed_out, truncated, collected, refused;
    struct timespec deadline, settled;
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
static const char *const states[] = {"running", "completed", "failed", "cancelled"};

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

static void forget_preview(void) {
    drop_fd(&preview_fd);
    json_decref(preview_args);
    preview_args = NULL;
    free(preview_cwd);
    preview_cwd = NULL;
    preview_readers = 0;
    preview_generation = 0;
}

void lt_agent_forget(void) {
    pthread_mutex_lock(&lock);
    forget_preview();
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

static bool kill_group(pid_t pid) {
    if (kill(-pid, SIGKILL) == 0) return true;
    return errno == ESRCH && kill(pid, SIGKILL) == 0;
}

static void stop(struct agent *a, bool timeout) {
    if (!a->stopping && kill_group(a->pid)) {
        a->stopping = true;
        a->timed_out = timeout;
    }
}

static void reap(struct agent *a, struct timespec t) {
    siginfo_t si = {0};
    // Observe without reaping so the group ID cannot be reused before cleanup.
    if (waitid(P_PID, (id_t)a->pid, &si, WEXITED | WNOHANG | WNOWAIT) == 0) {
        if (!si.si_pid) {
            if (closing || a->cancel_requested) stop(a, false);
            else if (reached(t, a->deadline)) stop(a, true);
            return;
        }
        kill_group(a->pid);
        pid_t reaped = waitpid(a->pid, NULL, WNOHANG);
        if (reaped != a->pid && !(reaped < 0 && errno == ECHILD)) return;
        // Private workspace worker exit code from v03_live_run; no provider
        // text is parsed or copied into the parent error receipt.
        a->refused = a->workspace && si.si_code == CLD_EXITED && si.si_status == 77;
        if (si.si_code == CLD_EXITED && si.si_status == 0) a->reaped_state = COMPLETED;
        else if (a->stopping && !a->timed_out && si.si_code == CLD_KILLED && si.si_status == SIGKILL)
            a->reaped_state = CANCELLED;
        else a->reaped_state = FAILED;
        if (si.si_code != CLD_KILLED || si.si_status != SIGKILL) a->timed_out = false;
    } else if (errno == ECHILD) {
        a->reaped_state = FAILED;
    } else {
        return;
    }
    a->pid = 0;
}

static void service(struct agent *a, struct timespec t) {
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
    pthread_cond_broadcast(&changed);
}

static void wake_worker(void) {
    const uint64_t one = 1;
    ssize_t n;
    do { n = write(wake_fd, &one, sizeof(one)); } while (n < 0 && errno == EINTR);
}

static void *pump(void *unused) {
    (void)unused;
    struct pollfd fds[2 * SLOT_LIMIT + 1];
    pthread_mutex_lock(&lock);
    for (;;) {
        size_t n = 1;
        bool active = false;
        struct timespec t = now();
        uint64_t pending;
        (void)read(wake_fd, &pending, sizeof(pending));
        fds[0] = (struct pollfd){ .fd = wake_fd, .events = POLLIN };
        for (size_t i = 0; i < count; ++i) {
            struct agent *a = &agents[i];
            if (a->state != RUNNING) continue;
            service(a, t);
            if (a->state != RUNNING) continue;
            active = true;
            if (a->fd >= 0) fds[n++] = (struct pollfd){ .fd = a->fd, .events = POLLIN };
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
    int rc = pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
    if (!rc) rc = pthread_cond_init(&changed, &attr);
    pthread_condattr_destroy(&attr);
    if (rc) return false;
    wake_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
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
    char *cwd = lt_path(*path ? path : ".", false, false, err);
    struct stat st;
    if (cwd && (stat(cwd, &st) || !S_ISDIR(st.st_mode))) {
        free(cwd);
        *err = "agent cwd must be an existing scoped directory";
        return NULL;
    }
    return cwd;
}

static int pin_scope(const char *path, bool readable, char **cwd, const char **err) {
    if (readable) return lt_child_pin(path, cwd, err);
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
        if (lt_child_root_valid(a->anchor, a->cwd)) {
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
    bool same = !strcmp(cwd, a->cwd) && (a->readable ? lt_child_same_directory(fd, a->anchor) :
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
    *a = (struct agent){ .fd = -1, .progressfd = -1, .anchor = -1 };
}

// The table is locked for launch/continue, so two callers cannot both use
// the last slot. Count runs, not retained receipts or reused agent IDs.
static size_t live_count(void) {
    size_t active = 0;
    for (size_t i = 0; i < count; ++i)
        if (agents[i].state == RUNNING) ++active;
    return active;
}

bool lt_agents_idle(void) {
    pthread_mutex_lock(&lock);
    bool idle = live_count() == 0;
    pthread_mutex_unlock(&lock);
    return idle;
}

static bool cap_available(unsigned cap, const char **err) {
    if (!cap || live_count() < cap) return true;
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
    pid_t pid = a->system ? lt_child(prompt, a->system, a->cwd, &fd, err) :
                           lt_child_agent(prompt, a->name, a->cwd, rootfd, spawn_cap != 0, workspace, &fd, &progressfd, &readable, err);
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
        if (!active || pthread_cond_timedwait(&changed, &lock, &end) != 0) return;
    }
}

static struct agent *lookup(const char *id, const char *kind) {
    if (!id || !*id) return NULL;
    for (size_t i = 0; i < count; ++i) {
        struct agent *a = &agents[i];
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
            json_object_get(args, "notify_when_done") || (json_object_get(args, "timeout") && s->timeout > LT_CHAT_AGENT_DEADLINE)) {
            *err = "unsupported delegated agent spawn arguments";
            return false;
        }
        if (!json_object_get(args, "timeout") || !s->timeout) s->timeout = LT_CHAT_AGENT_DEADLINE;
        default_wait = s->timeout < LT_CHAT_AGENT_WAIT_LIMIT ? s->timeout : LT_CHAT_AGENT_WAIT_LIMIT;
    }
    s->wait = job ? 0 : seconds(json_object_get(args, "wait"), default_wait, 0);
    if (!s->name || !*s->name || !s->prompt || !*s->prompt || !s->cwd || !s->model ||
        !s->label || s->timeout < 0 || s->wait < 0 || (spawn_cap && s->wait > LT_CHAT_AGENT_WAIT_LIMIT)) {
        *err = "invalid agent spawn arguments";
        return false;
    }
    if (*s->model && (!lt_provider || strcmp(s->model, lt_provider))) {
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

static json_t *spawn(json_t *args, bool job, bool child_read, unsigned spawn_cap,
                     unsigned workspace, const char **err) {
    struct spawn_args s;
    if (!parse_spawn(args, job, child_read, spawn_cap, workspace, &s, err)) return NULL;
    if (count == SLOT_LIMIT) { *err = "local agent table is full"; return NULL; }
    struct agent *a = &agents[count];
    *a = (struct agent){ .fd = -1, .progressfd = -1, .anchor = -1, .readable = s.readable };
    a->name = strdup(s.name);
    a->prompt = strdup(s.prompt);
    if (!a->name || !a->prompt) { *err = "cannot allocate local agent"; goto fail; }
    if (job) {
        a->system = lt_profile(s.name, err);
        if (!a->system) goto fail;
        a->cwd = directory(s.cwd, err);
        if (!a->cwd) goto fail;
    } else {
        if (s.workspace && (!preview_readers || (preview_readers & ~workspace))) {
            *err = "missing approved child workspace readers";
            goto fail;
        }
        a->anchor = s.workspace ? b1_workspace_pin(s.cwd, &a->cwd, err) :
                                  pin_scope(s.cwd, s.readable, &a->cwd, err);
        if (a->anchor < 0) goto fail;
        if ((s.readable || spawn_cap) && (preview_fd < 0 || !json_equal(args, preview_args) ||
                           !lt_child_same_directory(a->anchor, preview_fd) ||
                           (s.workspace && (!preview_cwd || strcmp(a->cwd, preview_cwd) ||
                                             !lt_child_root_valid(preview_fd, preview_cwd))))) {
            *err = "child read scope changed since the approval preview";
            goto fail;
        }
    }
    memcpy(a->label, s.label, strlen(s.label) + 1);
    if (!launch(a, s.prompt, job || spawn_cap ? s.timeout : 3600, s.readable || s.workspace ? a->anchor : -1,
                spawn_cap, s.workspace ? preview_readers : 0, err)) goto fail;
    snprintf(a->id, sizeof(a->id), "agent-%llu", serial);
    if (job) snprintf(a->job, sizeof(a->job), "job-%llu", serial);
    ++count;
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
    s->wait = seconds(json_object_get(args, "wait"), spawn_cap ? LT_CHAT_AGENT_WAIT_LIMIT : 300, 0);
    if (!s->next || !s->label || s->wait < 0 || json_is_true(json_object_get(args, "force")) ||
        (spawn_cap && (json_object_get(args, "force") || s->wait > LT_CHAT_AGENT_WAIT_LIMIT))) {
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
                         strcmp(a->cwd, preview_cwd) || !lt_child_same_directory(a->anchor, preview_fd))) {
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
    bool launched = launch(a, prompt, spawn_cap ? LT_CHAT_AGENT_DEADLINE : 3600,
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
        if (*a->job || (*filter && strcmp(filter, "all") && strcmp(filter, states[a->state]))) continue;
        if (json_array_append_new(rows, row(a, false)) < 0) { json_decref(rows); return NULL; }
    }
    return rows;
}

char *lt_agent_name(const char *name, json_t *args, unsigned spawn_cap, unsigned workspace, const char **err) {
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
char *lt_agent_scope(const char *name, json_t *args, unsigned spawn_cap, unsigned workspace, const char **err) {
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
    result = strdup(lt_workspace_csv(available));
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
            path, lt_workspace_csv(readers)) < 0) note = NULL;
        free(path);
    }
    if (!note) *err = "cannot display a safe child workspace approval";
    return note;
}

char *lt_agent_note(const char *name, json_t *args, bool child_read, unsigned spawn_cap,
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
            fd = s.workspace ? b1_workspace_pin(s.cwd, &cwd, err) : pin_scope(s.cwd, readable, &cwd, err);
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

char *lt_agents(const char *name, json_t *args, bool child_read, unsigned spawn_cap, unsigned workspace, const char **err) {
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

void lt_agents_close(void) {
    pthread_mutex_lock(&lock);
    forget_preview();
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
