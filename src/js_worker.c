#define _GNU_SOURCE
#include "js.h"
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <sys/stat.h>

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
    int llm, clip;
    long deadline;
    char rid[48];
    struct capture out, err;
} current;
static int channel = -1;
static long millis(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}
static void drain_pipe(struct capture *c) {
    char part[8192];
    for (int i = 0; i < 32; i++) {
        ssize_t n = read(c->fd, part, sizeof part);
        if (n <= 0)
            return;
        if ((size_t)n > CAP - c->used) {
            current.clip = 1;
            n = (ssize_t)(CAP - c->used);
        }
        for (ssize_t j = 0; j < n; j++)
            c->text[c->used++] = part[j] ? part[j] : '?';
    }
}
static void stop_worker(void) {
    if (current.pid > 0) {
        kill(-current.pid, SIGKILL);
        kill(current.pid, SIGKILL);
        while (waitpid(current.pid, NULL, 0) < 0 && errno == EINTR) {
        }
        current.pid = 0;
    }
}
static int launch(json_t *job, const char *cfg) {
    json_t *opts = json_object_get(job, "runner_config"), *args = json_object_get(opts, "args");
    const char *cwd = js_text(opts, "cwd"), *cmd = js_text(opts, "command");
    char *argv[260] = {0}, *env[8] = {"PATH=/usr/bin:/bin", "LANG=C.UTF-8", NULL};
    char home[4200], conf[4200], model[512];
    current.llm = !strcmp(js_text(job, "runner_type"), "llm");
    if (current.llm) {
        const char *m = js_text(opts, "model");
        if (strlen(m) > 470 || strlen(cfg) > 4096 || !getenv("HOME") || strlen(getenv("HOME")) > 4096)
            return -1;
        snprintf(home, sizeof home, "HOME=%s", getenv("HOME"));
        snprintf(conf, sizeof conf, "TERM_LLM_CONFIG=%s", cfg);
        snprintf(model, sizeof model, "ollama%s%s", *m ? ":" : "", m);
        env[2] = home;
        env[3] = conf;
        cmd = "/proc/self/exe";
        char *a[] = {"term-llm",
                     "ask",
                     "--text",
                     "--no-spinner",
                     "--no-session",
                     "-p",
                     model,
                     "--",
                     (char *)js_text(opts, "instructions"),
                     NULL};
        memcpy(argv, a, sizeof a);
    } else {
        if (*cmd != '/' || json_array_size(args) > 256)
            return -1;
        argv[0] = (char *)cmd;
        size_t i;
        json_t *v;
        json_array_foreach(args, i, v) argv[i + 1] = (char *)json_string_value(v);
    }
    int out[2], err[2];
    if (pipe2(out, O_CLOEXEC))
        return -1;
    if (pipe2(err, O_CLOEXEC)) {
        close(out[0]);
        close(out[1]);
        return -1;
    }
    pid_t parent = getpid(), pid = fork();
    if (!pid) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent || setpgid(0, 0))
            _exit(126);
        int in = open("/dev/null", O_RDONLY);
        if (in < 0 || dup2(in, 0) < 0 || dup2(out[1], 1) < 0 || dup2(err[1], 2) < 0)
            _exit(126);
        if (close_range(3, ~0u, 0))
            _exit(126);
        if (*cwd && chdir(cwd))
            _exit(126);
        signal(SIGPIPE, SIG_DFL);
        execve(cmd, argv, env);
        _exit(127);
    }
    close(out[1]);
    close(err[1]);
    if (pid < 0) {
        close(out[0]);
        close(err[0]);
        return -1;
    }
    current.pid = pid;
    setpgid(pid, pid);
    current.out.fd = out[0];
    current.err.fd = err[0];
    fcntl(out[0], F_SETFL, O_NONBLOCK);
    fcntl(err[0], F_SETFL, O_NONBLOCK);
    current.deadline = millis() + 1000L * json_integer_value(json_object_get(job, "timeout_seconds"));
    return 0;
}
static int finish(sqlite3 *db, json_t *r, const char *s, int rc) {
    return js_sql(db, "BEGIN IMMEDIATE") ||
           js_finish(db, r, s, rc, current.out.text, current.err.text, current.clip, current.llm) ||
           js_sql(db, "COMMIT");
}
static int tick(sqlite3 *db, const char *cfg) {
    if (current.pid) {
        drain_pipe(&current.out);
        drain_pipe(&current.err);
        json_t *r = js_one(db, "SELECT doc FROM runs WHERE id=?", current.rid);
        if (!r)
            return -1;
        const char *status = NULL;
        int code = -1, st = 0;
        if (!strcmp(js_text(r, "status"), "cancel_requested"))
            status = "cancelled";
        else if (millis() >= current.deadline)
            status = "timed_out";
        if (status)
            stop_worker();
        else {
            pid_t done = waitpid(current.pid, &st, WNOHANG);
            if (!done) {
                json_decref(r);
                return 0;
            }
            if (done > 0) {
                kill(-done, SIGKILL);
                if (WIFEXITED(st))
                    code = WEXITSTATUS(st);
            }
            status = code ? "failed" : "succeeded";
            current.pid = 0;
        }
        drain_pipe(&current.out);
        drain_pipe(&current.err);
        close(current.out.fd);
        close(current.err.fd);
        int rc = finish(db, r, status, code);
        json_decref(r);
        return rc;
    }
    json_t *r = js_one(db, "SELECT doc FROM runs WHERE status='queued' ORDER BY rowid LIMIT 1", NULL);
    if (!r)
        return 0;
    memset(&current, 0, sizeof current);
    json_t *job = js_one(db, "SELECT doc FROM jobs WHERE id=?", js_text(r, "job_id"));
    char stamp[32];
    js_now(time(NULL), stamp);
    snprintf(current.rid, sizeof current.rid, "%s", js_text(r, "id"));
    json_object_set_new(r, "status", json_string("running"));
    json_object_set_new(r, "started_at", json_string(stamp));
    json_object_set_new(r, "updated_at", json_string(stamp));
    json_object_set_new(r, "worker_id", json_string("worker_local"));
    int rc = js_sql(db, "BEGIN IMMEDIATE") || js_put(db, "runs", r, 0) ||
             js_event(db, current.rid, "running", "Worker started") || js_sql(db, "COMMIT");
    if (!rc && (!job || launch(job, cfg)))
        rc = finish(db, r, "failed", 126);
    json_decref(job);
    json_decref(r);
    return rc;
}
static int transfer(int fd, void *p, size_t n, int send_msg) {
    size_t done = 0;
    while (done < n) {
        ssize_t k = send_msg ? send(fd, (char *)p + done, n - done, MSG_NOSIGNAL)
                             : read(fd, (char *)p + done, n - done);
        if (k < 0 && errno == EINTR)
            continue;
        if (k <= 0)
            return -1;
        done += k;
    }
    return 0;
}
static int service(int fd, const char *cfg) {
    umask(077);
    sqlite3 *db = js_open();
    if (!db)
        return 1;
    int due;
    do {
        due = js_due(db, 1);
    } while (due == 1);
    uint32_t ok = 1;
    if (due < 0 || transfer(fd, &ok, sizeof ok, 1))
        return 1;
    struct pollfd p[3] = {{fd, POLLIN, 0}, {-1, POLLIN, 0}, {-1, POLLIN, 0}};
    time_t prev = 0;
    for (;;) {
        p[1].fd = current.pid ? current.out.fd : -1;
        p[2].fd = current.pid ? current.err.fd : -1;
        int n = poll(p, 3, 80);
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
            json_t *res = req ? js_dispatch(db, req, &code) : NULL;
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
        time_t now = time(NULL);
        if (now != prev) {
            prev = now;
            for (int i = 0; i < 64 && js_due(db, 0) > 0; i++) {
            }
        }
        if (tick(db, cfg))
            break;
    }
    stop_worker();
    sqlite3_close(db);
    return 0;
}
uint64_t term_js(uint64_t op, const uint8_t *data, size_t size, uint8_t *out, size_t cap) {
    if (!op) {
        if (size >= 4096 || channel >= 0)
            return 0;
        int pair[2];
        if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair))
            return 0;
        pid_t pid = fork();
        if (pid < 0) {
            close(pair[0]);
            close(pair[1]);
            return 0;
        }
        if (!pid) {
            char cfg[4096];
            memcpy(cfg, data, size);
            cfg[size] = 0;
            close(pair[0]);
            if (dup2(pair[1], 3) < 0 || close_range(4, ~0u, 0))
                _exit(1);
            _exit(service(3, cfg));
        }
        channel = pair[0];
        close(pair[1]);
        uint32_t ready = 0;
        return !transfer(channel, &ready, 4, 0) && ready == 1;
    }
    uint32_t len = (uint32_t)size, hdr[2];
    if (channel < 0 || size > 1048576 || transfer(channel, &len, 4, 1) ||
        transfer(channel, (void *)data, size, 1) || transfer(channel, hdr, 8, 0) || hdr[1] > cap ||
        transfer(channel, out, hdr[1], 0))
        return 0;
    return (uint64_t)hdr[0] * 10000000 + hdr[1];
}
