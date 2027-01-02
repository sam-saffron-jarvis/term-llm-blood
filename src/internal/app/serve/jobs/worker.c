#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/app/serve/jobs/runner/events.h"
#include "internal/app/serve/jobs/runner/result.h"
#include "internal/app/serve/jobs/runner/worker.h"
#include "internal/tools/jobtools/queued_job_enqueue.h"
#include "internal/app/serve/jobs/jobs.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

// One private child owns the scheduler DB. Never hold a write transaction
// while running a program. Committed running markers are not replayable.
#define CAP 65536
struct capture {
    int fd;
    size_t used;
    char text[CAP + 1];
};
static struct {
    pid_t pid;
    int llm, named, clip, bad_output, progress_fd;
    long deadline;
    const char *stop;
    char rid[48];
    struct capture out, err;
    NamedJobEvents events;
} current;
static int channel = -1;
static pid_t private_service_pid;
static volatile sig_atomic_t stopping;

/* These bindings come only from the installed web listener's startup, not
 * from incoming requests. */
struct web_scope {
    int dirfd;
    const char *workspace;
    const char *endpoint;
};
static long millis(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}
static void close_fd(int *fd) {
    if (*fd >= 0) {
        close(*fd);
        *fd = -1;
    }
}
static void request_stop(int sig) {
    (void)sig;
    stopping = 1;
}
static void stop_private_service(void) {
    close_fd(&channel);
    if (private_service_pid <= 0)
        return;
    long until = millis() + 1000;
    for (;;) {
        pid_t child = waitpid(private_service_pid, NULL, WNOHANG);
        if (child == private_service_pid || (child < 0 && errno != EINTR))
            break;
        if (millis() >= until) {
            /* Its PID still belongs to our unreaped child. The actor has
             * its own parent-death guard; don't block exit indefinitely. */
            (void)kill(private_service_pid, SIGKILL);
            (void)waitpid(private_service_pid, NULL, WNOHANG);
            break;
        }
        (void)poll(NULL, 0, 5);
    }
    private_service_pid = 0;
}
static int private_cwd(const struct web_scope *scope) {
    struct stat pinned, current_dir;
    char physical[PATH_MAX];
    return fstat(scope->dirfd, &pinned) || !realpath(scope->workspace, physical) ||
           strcmp(physical, scope->workspace) || stat(physical, &current_dir) ||
           pinned.st_dev != current_dir.st_dev || pinned.st_ino != current_dir.st_ino ||
           fchdir(scope->dirfd) || !getcwd(physical, sizeof physical) ||
           strcmp(physical, scope->workspace);
}
static void drain_pipe(struct capture *c, int discard) {
    if (c->fd < 0)
        return;
    char part[8192];
    for (int i = 0; i < 32; i++) {
        ssize_t n = read(c->fd, part, sizeof part);
        if (n <= 0) {
            if (!n || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR))
                close_fd(&c->fd);
            return;
        }
        if (discard)
            continue;
        if ((size_t)n > CAP - c->used) {
            current.clip = 1;
            n = (ssize_t)(CAP - c->used);
        }
        for (ssize_t j = 0; j < n; j++) {
            if (current.named && !part[j])
                current.bad_output = 1;
            c->text[c->used++] = part[j] ? part[j] : '?';
        }
    }
}

/* The unreaped leader keeps its PID reserved until group signalling is done.
 * Never signal a numeric PID/group once it may have been recycled. */
static int worker_state(void) {
    siginfo_t info = {0};
    if (waitid(P_PID, (id_t)current.pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0)
        return errno == EINTR ? 0 : -1;
    return !!info.si_pid;
}
static void signal_worker(void) {
    (void)kill(-current.pid, SIGKILL);
    (void)kill(current.pid, SIGKILL); /* Child may not yet have called setpgid. */
}
static void close_worker_fds(void) {
    close_fd(&current.out.fd);
    close_fd(&current.err.fd);
    close_fd(&current.progress_fd);
}
static int progress(sqlite3 *db) {
    if (current.progress_fd < 0)
        return 0;
    int state = named_job_events_drain(&current.events, current.progress_fd, db, current.rid);
    if (state)
        close_fd(&current.progress_fd);
    return state < 0 ? -1 : 0;
}

/* Only the original text job schema may reach legacy ask. A malformed named
 * config, including one missing agent_name, must not downgrade to plain ask. */
static int legacy_config(json_t *opts) {
    if (!json_is_object(opts) || !*js_text(opts, "instructions"))
        return 0;
    const char *key;
    json_t *v;
    json_object_foreach(opts, key, v) {
        if (!json_is_string(v) || (strcmp(key, "instructions") && strcmp(key, "cwd") &&
                                   strcmp(key, "provider") && strcmp(key, "model")))
            return 0;
    }
    const char *provider = js_text(opts, "provider");
    size_t len = strlen(provider);
    if (len > 128) return 0;
    for (size_t i = 0; i < len; i++) {
        char c = provider[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
              (i && (c == '-' || c == '_')))) return 0;
    }
    return !len || len == json_string_length(json_object_get(opts, "provider"));
}

/* The tools implementation also checks overlap with the live store path,
 * before the self-exec removes the serve process's ambient environment. */
extern const char *named_job_tools_check_launch(const char *, const char *, const char *);

static int launch(sqlite3 *db, json_t *job, const char *cfg, const struct web_scope *scope) {
    json_t *opts = json_object_get(job, "runner_config"), *args = json_object_get(opts, "args");
    const char *cwd = js_text(opts, "cwd"), *cmd = js_text(opts, "command"), *dbpath = NULL;
    char *argv[260] = {0}, *env[7] = {"PATH=/usr/bin:/bin", "LANG=C.UTF-8", NULL};
    char home[4200], conf[4200], registry[4200], model[512], endpoint[4200];
    int input = -1, out[2] = {-1, -1}, err[2] = {-1, -1}, events[2] = {-1, -1};
    int rc = -1;
    json_int_t timeout = json_integer_value(json_object_get(job, "timeout_seconds"));
    if (timeout < 1 || timeout > 86400)
        return -1;
    if (scope && (!current.named || strcmp(cwd, scope->workspace) ||
                  !queued_job_launch_allowed(db, job, cfg)))
        return -1;
    if (current.llm) {
        const char *dir = getenv("HOME");
        if (!dir || strlen(dir) > 4096 || strlen(cfg) > 4096)
            return -1;
        snprintf(home, sizeof home, "HOME=%s", dir);
        snprintf(conf, sizeof conf, "TERM_LLM_CONFIG=%s", cfg);
        env[2] = home;
        env[3] = conf;
        cmd = "/proc/self/exe";
        if (current.named) {
            if (*cwd != '/' || !*cfg || *dir != '/' ||
                !(dbpath = sqlite3_db_filename(db, "main")) || !*dbpath)
                return -1;
            // Preserve only the exact user registry root. Dropping a custom
            // XDG root could select an unrelated same-name profile in HOME.
            const char *xdg = getenv("XDG_CONFIG_HOME");
            if (xdg && *xdg == '/') {
                if (strlen(xdg) >= 4096)
                    return -1;
                snprintf(registry, sizeof registry, "XDG_CONFIG_HOME=%s", xdg);
                env[4] = registry;
            }
            if (scope) {
                snprintf(endpoint, sizeof endpoint, "TERM_LLM_JOB_ENDPOINT=%s", scope->endpoint);
                env[env[4] ? 5 : 4] = endpoint;
            }
            argv[0] = "term-llm";
            argv[1] = "__named-job";
            input = named_job_worker_input(opts);
            if (input < 0 || named_job_worker_pipe(events))
                goto done;
        } else {
            const char *m = js_text(opts, "model"), *provider = js_text(opts, "provider");
            if (!legacy_config(opts) || strlen(m) > 470)
                return -1;
            if (!*provider) provider = "ollama";
            int n = snprintf(model, sizeof model, "%s%s%s", provider, *m ? ":" : "", m);
            if (n < 0 || (size_t)n >= sizeof model) return -1;
            char *a[] = {"term-llm",
                         "ask",
                         "--text",
                         "--no-spinner",
                         "--no-session",
                         "--tools=none",
                         "--no-search",
                         "-p",
                         model,
                         "--",
                         (char *)js_text(opts, "instructions"),
                         NULL};
            memcpy(argv, a, sizeof a);
        }
    } else {
        if (strcmp(js_text(job, "runner_type"), "program") || *cmd != '/' ||
            json_array_size(args) > 256)
            return -1;
        argv[0] = (char *)cmd;
        size_t i;
        json_t *v;
        json_array_foreach(args, i, v) {
            if (!(argv[i + 1] = (char *)json_string_value(v)))
                return -1;
        }
    }
    if (named_job_worker_pipe(out) || named_job_worker_pipe(err))
        goto done;

    pid_t parent = getpid(), pid = fork();
    if (!pid) {
        if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0L, 0L, 0L) || getppid() != parent ||
            setpgid(0, 0))
            _exit(126);
        int in = open("/dev/null", O_RDONLY);
        if (in < 0 || dup2(in, STDIN_FILENO) < 0 || dup2(out[1], STDOUT_FILENO) < 0 ||
            dup2(err[1], STDERR_FILENO) < 0)
            _exit(126);
        if (current.named) {
            char absolute[4096];
            if (*cfg != '/') {
                if (!getcwd(absolute, sizeof absolute))
                    _exit(67);
                size_t n = strlen(absolute);
                if (n + 1 + strlen(cfg) >= sizeof absolute)
                    _exit(67);
                absolute[n++] = '/';
                strcpy(absolute + n, cfg);
                cfg = absolute;
                snprintf(conf, sizeof conf, "TERM_LLM_CONFIG=%s", cfg);
            }
            /* The private scheduler changed to / at startup. Apply every
             * existing job exclusion there, then enter the pinned root. */
            if (scope && (named_job_tools_check_launch(cwd, cfg, dbpath) || private_cwd(scope)))
                _exit(69);
            if (dup2(input, NAMED_JOB_INPUT_FD) < 0 || dup2(events[1], NAMED_JOB_PROGRESS_FD) < 0 ||
                close_range(NAMED_JOB_FIRST_TEMP_FD, ~0u, 0) ||
                prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L))
                _exit(126);
            if (!scope && named_job_tools_check_launch(cwd, cfg, dbpath))
                _exit(69);
        } else if (close_range(3, ~0u, 0))
            _exit(126);
        if (!scope && *cwd && chdir(cwd))
            _exit(current.named ? 69 : 126);
        signal(SIGPIPE, SIG_DFL);
        sigset_t clear;
        sigemptyset(&clear);
        if (sigprocmask(SIG_SETMASK, &clear, NULL) < 0)
            _exit(126);
        execve(cmd, argv, env);
        _exit(127);
    }
    if (pid < 0)
        goto done;
    current.pid = pid;
    (void)setpgid(pid, pid);
    current.out.fd = out[0];
    current.err.fd = err[0];
    current.progress_fd = events[0];
    out[0] = err[0] = events[0] = -1;
    current.deadline = millis() + 1000L * timeout;
    rc = 0;
done:
    close_fd(&input);
    close_fd(&out[0]);
    close_fd(&out[1]);
    close_fd(&err[0]);
    close_fd(&err[1]);
    close_fd(&events[0]);
    close_fd(&events[1]);
    return rc;
}
static int commit(sqlite3 *db, int rc) {
    if (!rc && !js_sql(db, "COMMIT"))
        return 0;
    js_sql(db, "ROLLBACK");
    return -1;
}
static int finish(sqlite3 *db, json_t *r, const char *s, int rc) {
    if (js_sql(db, "BEGIN IMMEDIATE"))
        return -1;
    if (!current.named)
        return commit(db, js_finish(db, r, s, rc, current.out.text, current.err.text, current.clip,
                                    current.llm));
    /* Never publish actor stderr: native libraries may use it on unexpected
     * failures. Only fixed scheduler messages can reach a named receipt. */
    const char *message = rc == 73                   ? "invalid job response encoding"
                          : (rc == 126 || rc == 127) ? "cannot start isolated job runner"
                                                     : "";
    return commit(db, js_finish_llm(db, r, s, rc, current.out.text, message, current.clip));
}
static int active_tick(sqlite3 *db) {
    json_t *r = js_one(db, "SELECT doc FROM runs WHERE id=?", current.rid);
    if (!r)
        return -1;
    const char *stop = NULL;
    if (!strcmp(js_text(r, "status"), "cancel_requested"))
        stop = "cancelled";
    else if (millis() >= current.deadline)
        stop = "timed_out";
    else if (current.stop)
        stop = current.stop;
    else if (progress(db))
        stop = "failed";

    int state = worker_state();
    if (state < 0) {
        json_decref(r);
        return -1;
    }
    if (stop && !current.stop) {
        signal_worker();
        close_fd(&current.progress_fd);
    }
    current.stop = stop;
    drain_pipe(&current.out, 0);
    drain_pipe(&current.err, current.named);
    if (!state) {
        json_decref(r);
        return 0;
    }

    /* On ordinary exit allow the final buffered progress to reach storage.
     * There is no such flush after cancellation or timeout. */
    signal_worker();
    int st = 0;
    pid_t done = waitpid(current.pid, &st, WNOHANG);
    if (done != current.pid) {
        json_decref(r);
        return done < 0 && errno != EINTR ? -1 : 0;
    }
    current.pid = 0;
    int code = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
    if (!stop && (progress(db) ||
                  (current.named && !code &&
                   (current.events.active_call || current.progress_fd >= 0 ||
                    !current.events.turns || current.events.turns != current.events.requests))))
        stop = "failed";
    if (stop)
        code = !strcmp(stop, "failed") ? 72 : -1;
    if (current.named && !code && !current.clip) {
        json_t *utf8 = current.bad_output ? NULL : json_stringn(current.out.text, current.out.used);
        if (!utf8)
            code = 73;
        json_decref(utf8);
    }
    close_worker_fds();
    int rc = finish(db, r, stop ? stop : code ? "failed" : "succeeded", code);
    json_decref(r);
    return rc;
}
static int tick(sqlite3 *db, const char *cfg, const struct web_scope *scope) {
    if (current.pid)
        return active_tick(db);
    json_t *r =
        js_one(db, "SELECT doc FROM runs WHERE status='queued' ORDER BY rowid LIMIT 1", NULL);
    if (!r)
        return 0;
    memset(&current, 0, sizeof current);
    current.out.fd = current.err.fd = current.progress_fd = -1;
    json_t *job = js_one(db, "SELECT doc FROM jobs WHERE id=?", js_text(r, "job_id"));
    current.llm = !strcmp(js_text(job, "runner_type"), "llm");
    current.named =
        current.llm && json_object_get(json_object_get(job, "runner_config"), "agent_name");
    char stamp[32];
    js_now(time(NULL), stamp);
    snprintf(current.rid, sizeof current.rid, "%s", js_text(r, "id"));
    int rc = -1;
    if (!json_object_set_new(r, "status", json_string("running")) &&
        !json_object_set_new(r, "started_at", json_string(stamp)) &&
        !json_object_set_new(r, "updated_at", json_string(stamp)) &&
        !json_object_set_new(r, "worker_id", json_string("worker_local")) &&
        !js_sql(db, "BEGIN IMMEDIATE"))
        rc = commit(db, js_put(db, "runs", r, 0) ||
                            js_event(db, current.rid, "running", "Worker started"));
    if (!rc && (!job || launch(db, job, cfg, scope)))
        rc = finish(db, r, "failed", 126);
    json_decref(job);
    json_decref(r);
    return rc;
}

static void shutdown_worker(sqlite3 *db) {
    if (!current.pid)
        return;
    if (worker_state() >= 0)
        signal_worker();
    close_worker_fds();
    long until = millis() + 250;
    for (;;) {
        pid_t child = waitpid(current.pid, NULL, WNOHANG);
        if (child == current.pid || (child < 0 && errno == ECHILD))
            break;
        if ((child < 0 && errno != EINTR) || millis() >= until)
            return; /* Uninterruptible task: next owner recovers the marker. */
        (void)poll(NULL, 0, 5);
    }
    current.pid = 0;
    json_t *r = js_one(db, "SELECT doc FROM runs WHERE id=?", current.rid);
    if (r && !js_sql(db, "BEGIN IMMEDIATE"))
        (void)commit(db, js_interrupt(db, r));
    json_decref(r);
}

/* The private socket carries bounded complete frames. An unavailable owner
 * or scheduler cannot indefinitely block its peer on a partial frame. */
static int transfer(int fd, void *p, size_t n, int send_msg) {
    long until = millis() + 5000;
    size_t done = 0;
    while (done < n) {
        long left = until - millis();
        if (left <= 0 || stopping)
            return -1;
        ssize_t k = send_msg ? send(fd, (char *)p + done, n - done, MSG_NOSIGNAL | MSG_DONTWAIT)
                             : recv(fd, (char *)p + done, n - done, MSG_DONTWAIT);
        if (k < 0 && errno == EINTR)
            continue;
        if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd f = {fd, send_msg ? POLLOUT : POLLIN, 0};
            int ready = poll(&f, 1, (int)left);
            if (ready > 0 || (ready < 0 && errno == EINTR))
                continue;
            return -1;
        }
        if (k <= 0)
            return -1;
        done += (size_t)k;
    }
    return 0;
}
static int service(int fd, const char *cfg, const struct web_scope *scope, const char *parent) {
    umask(077);
    if (signal(SIGCHLD, SIG_DFL) == SIG_ERR)
        return 1;
    sqlite3 *db = scope ? queued_job_open(cfg, parent, scope->workspace) : js_open();
    if (!db)
        return 1;
    int due = 0;
    if (!scope) {
        do {
            due = js_due(db, 1);
            struct pollfd owner = {fd, 0, 0};
            if (poll(&owner, 1, 0) > 0 && (owner.revents & (POLLHUP | POLLERR | POLLNVAL))) {
                due = -1;
                break;
            }
        } while (due == 1);
    }
    uint32_t ok = 1;
    if (due < 0 || transfer(fd, &ok, sizeof ok, 1)) {
        sqlite3_close(db);
        return 1;
    }
    struct pollfd p[4] = {{fd, POLLIN, 0}, {-1, POLLIN, 0}, {-1, POLLIN, 0}, {-1, POLLIN, 0}};
    time_t prev = 0;
    while (!stopping) {
        p[1].fd = current.pid ? current.out.fd : -1;
        p[2].fd = current.pid ? current.err.fd : -1;
        p[3].fd = current.pid ? current.progress_fd : -1;
        int n = poll(p, 4, 80);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 || (p[0].revents & (POLLHUP | POLLERR | POLLNVAL)))
            break;
        if (p[0].revents & POLLIN) {
            uint32_t len;
            if (transfer(fd, &len, 4, 0) || len > 1048576)
                break;
            char *buf = malloc(len);
            if (!buf || transfer(fd, buf, len, 0)) {
                free(buf);
                break;
            }
            json_t *req = json_loadb(buf, len, JSON_REJECT_DUPLICATES, NULL);
            free(buf);
            int code = 400;
            json_t *res = req ? (scope ? queued_job_dispatch(db, req, &code) : js_dispatch(db, req, &code))
                              : NULL;
            json_decref(req);
            char *body = res ? json_dumps(res, JSON_COMPACT) : NULL;
            json_decref(res);
            size_t size = body ? strlen(body) : 0;
            if (size > 4194304) {
                code = 413;
                size = 0;
            }
            uint32_t hdr[2] = {(uint32_t)code, (uint32_t)size};
            int fail = transfer(fd, hdr, sizeof hdr, 1) || transfer(fd, body, size, 1);
            free(body);
            if (fail)
                break;
        }
        if (stopping)
            break;
        if (!scope) {
            time_t now = time(NULL);
            if (now != prev) {
                prev = now;
                for (int i = 0; i < 64 && js_due(db, 0) > 0; i++) {
                }
            }
        }
        if (tick(db, cfg, scope))
            break;
    }
    shutdown_worker(db);
    sqlite3_close(db);
    return 0;
}
static int private_service(int fd, pid_t listener, const uint8_t *data, size_t size) {
    /* A foreground interrupt must not reach this service as a process-group
     * signal. Exit when the listener (not a browser or response) goes away. */
    struct sigaction stop = {.sa_handler = request_stop};
    sigemptyset(&stop.sa_mask);
    sigset_t mask;
    sigemptyset(&mask);
    if (setpgid(0, 0) || sigaction(SIGTERM, &stop, NULL) ||
        sigprocmask(SIG_SETMASK, &mask, NULL) ||
        prctl(PR_SET_PDEATHSIG, (unsigned long)SIGTERM, 0L, 0L, 0L) || getppid() != listener)
        return 1;
    json_t *options = json_loadb((const char *)data, size, JSON_REJECT_DUPLICATES, NULL);
    const char *file = js_text(options, "file"), *parent = js_text(options, "parent"),
               *workspace = js_text(options, "workspace"), *endpoint = js_text(options, "endpoint");
    struct web_scope scope = {.dirfd = -1, .workspace = workspace, .endpoint = endpoint};
    char physical[PATH_MAX], cfg[PATH_MAX];
    int rc = 1;
    if (json_object_size(options) == 4 && *file && *parent && *endpoint && strlen(endpoint) < 4096 &&
        *workspace == '/' && workspace[1] && realpath(file, cfg) &&
        getcwd(physical, sizeof physical) && !strcmp(workspace, physical) &&
        (scope.dirfd = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC)) >= 0 &&
        !private_cwd(&scope) && !chdir("/") && !stopping)
        rc = service(fd, cfg, &scope, parent);
    close_fd(&scope.dirfd);
    json_decref(options);
    return rc;
}
uint64_t term_js(uint64_t op, const uint8_t *data, size_t size, uint8_t *out, size_t cap) {
    if (op == 0 || op == 2) {
        if ((!data && size) || (op == 2 && !size) || size >= (op == 2 ? 65536 : 4096) ||
            channel >= 0 || private_service_pid > 0)
            return 0;
        int pair[2];
        if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair))
            return 0;
        pid_t owner = getpid(), pid = fork();
        if (pid < 0) {
            close(pair[0]);
            close(pair[1]);
            return 0;
        }
        if (!pid) {
            close(pair[0]);
            if (dup2(pair[1], 3) < 0 || close_range(4, ~0u, 0))
                _exit(1);
            if (op == 2)
                _exit(private_service(3, owner, data, size));
            char cfg[4096];
            if (size)
                memcpy(cfg, data, size);
            cfg[size] = 0;
            _exit(service(3, cfg, NULL, NULL));
        }
        channel = pair[0];
        close(pair[1]);
        if (op == 2) {
            private_service_pid = pid;
            if (atexit(stop_private_service)) {
                stop_private_service();
                return 0;
            }
        }
        uint32_t ready = 0;
        if (!transfer(channel, &ready, 4, 0) && ready == 1)
            return 1;
        if (op == 2)
            stop_private_service();
        else
            close_fd(&channel);
        return 0;
    }
    uint32_t len = (uint32_t)size, hdr[2];
    if (channel < 0 || size > 1048576 || op != (private_service_pid > 0 ? 3 : 1))
        return 0;
    if (transfer(channel, &len, 4, 1) || transfer(channel, (void *)data, size, 1) ||
        transfer(channel, hdr, 8, 0) || hdr[1] > cap || transfer(channel, out, hdr[1], 0)) {
        close_fd(&channel);
        return 0;
    }
    return (uint64_t)hdr[0] * 10000000 + hdr[1];
}
