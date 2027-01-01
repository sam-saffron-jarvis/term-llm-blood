#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/llm/providers/clibin/claude.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

extern int cli_executable(const char *, char *, size_t);
extern int cli_spawn(const char *, char *const[], char *const[], int, pid_t *, int *, int *, int *);
extern void acp_reap(pid_t);
extern int acp_http(int, const char *, char **, size_t *);
extern int acp_reply(int, const char *);
extern int acp_hold(int);
extern int acp_event(int, const char *);

enum {
    HELD_MAX = 64,
    ERR_TAIL = 8192,
    STARTUP_MS = 120000, // until the model first responds, not a limit on an answer
    POLL_MS = 40
};

/* What the next round needs to recognize the child it left waiting, and what
 * the next user turn needs to resume the finished session. Blood owns both
 * formats. The session note survives the child. */
static char *session_note;

static struct {
    char dir[PATH_MAX], config[PATH_MAX + 16], key[65], nonce[33], secret[8192];
    char *buf, *writeq, *incoming, *note;
    size_t used, scanned, capacity, left, at, received;
    int listener, client, in, out, err, held[HELD_MAX], closing, parked, progressed, ended;
    char tail[ERR_TAIL + 1];
    size_t tail_len;
    pid_t pid, owner;
    uint64_t started, deadline, active;
} cl = {.listener = -1, .client = -1, .in = -1, .out = -1, .err = -1};

static uint64_t clock_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t))
        return 0;
    return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000;
}

static int random_hex(char *out, size_t len) {
    unsigned char x[32];
    if (len > sizeof x || getrandom(x, len, 0) != (ssize_t)len)
        return 0;
    for (size_t i = 0; i < len; i++)
        snprintf(out + 2 * i, 3, "%02x", x[i]);
    explicit_bzero(x, sizeof x);
    return 1;
}

static void drop(int *fd) {
    if (*fd >= 0)
        close(*fd);
    *fd = -1;
}

int claude_is_parked(void) { return cl.pid > 0 && cl.parked; }

void claude_stop(void) {
    drop(&cl.listener);
    drop(&cl.client);
    drop(&cl.in);
    drop(&cl.out);
    drop(&cl.err);
    if (cl.pid > 0)
        for (int i = 0; i < HELD_MAX; i++)
            drop(&cl.held[i]);
    /* A forked copy of this process owns neither the child nor its files. */
    if (cl.pid > 0 && cl.owner == getpid())
        acp_reap(cl.pid);
    if (*cl.dir && cl.owner == getpid()) {
        unlink(cl.config);
        rmdir(cl.dir);
    }
    free(cl.buf);
    free(cl.incoming);
    if (cl.writeq)
        explicit_bzero(cl.writeq, cl.at + cl.left);
    free(cl.writeq);
    free(cl.note);
    explicit_bzero(&cl, sizeof cl);
    cl.listener = cl.client = cl.in = cl.out = cl.err = -1;
}

static int bind_tools(char *url, size_t cap) {
    struct sockaddr_in sa = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t len = sizeof sa;
    cl.listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (cl.listener < 0 || bind(cl.listener, (void *)&sa, sizeof sa) || listen(cl.listener, 64) ||
        getsockname(cl.listener, (void *)&sa, &len) || !random_hex(cl.key, 32))
        return 0;
    snprintf(url, cap, "http://127.0.0.1:%u/mcp", ntohs(sa.sin_port));
    return 1;
}

/* The bridge address and its bearer go in a private file, never in argv. */
static int write_config(const char *url) {
    const char *temp = getenv("TMPDIR");
    if (!temp || *temp != '/')
        temp = "/tmp";
    if (snprintf(cl.dir, sizeof cl.dir, "%s/term-llm-claude-XXXXXX", temp) >= (int)sizeof cl.dir || !mkdtemp(cl.dir)) {
        cl.dir[0] = 0;
        return 0;
    }
    snprintf(cl.config, sizeof cl.config, "%s/mcp.json", cl.dir);
    int fd = open(cl.config, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return 0;
    /* A tool may wait for an approval, so allow more than an hour. */
    int n = dprintf(fd,
                    "{\"mcpServers\":{\"term-llm\":{\"type\":\"http\",\"url\":\"%s\",\"timeout\":3900000,"
                    "\"headers\":{\"Authorization\":\"Bearer %s\"}}}}",
                    url, cl.key);
    return !close(fd) && n > 0;
}

static ssize_t pipe_write(int fd, const void *buf, size_t n) {
    sigset_t set, old, pending;
    sigemptyset(&set);
    sigaddset(&set, SIGPIPE);
    if (pthread_sigmask(SIG_BLOCK, &set, &old))
        return -1;
    sigpending(&pending);
    ssize_t wrote = write(fd, buf, n);
    int err = errno;
    if (wrote < 0 && err == EPIPE && !sigismember(&pending, SIGPIPE)) {
        struct timespec now = {0};
        sigtimedwait(&set, NULL, &now);
    }
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    errno = err;
    return wrote;
}

/* A child that exits early breaks this pipe. Its stderr explains why, so keep
 * reading rather than failing here. */
static void flush_input(void) {
    if (!cl.left || cl.in < 0)
        return;
    ssize_t n = pipe_write(cl.in, cl.writeq + cl.at, cl.left);
    if (n < 0 && (errno == EINTR || errno == EAGAIN))
        return;
    if (n <= 0) {
        cl.left = 0;
        drop(&cl.in);
        return;
    }
    cl.at += (size_t)n;
    cl.left -= (size_t)n;
    if (!cl.left && cl.closing)
        drop(&cl.in);
}

/* The write end closes before exec, so the child reads to end of file. */
static int secret_pipe(const char *secret) {
    int fds[2];
    if (pipe2(fds, O_CLOEXEC))
        return -1;
    int ok = pipe_write(fds[1], secret, strlen(secret)) == (ssize_t)strlen(secret);
    close(fds[1]);
    /* Keep clear of the numbers that the spawn helper assigns in the child. */
    int fd = ok ? fcntl(fds[0], F_DUPFD_CLOEXEC, 16) : -1;
    close(fds[0]);
    return fd;
}

const char *claude_launch(const json_t *plan, const json_t *provider_env, const struct claude_proxy *proxy,
                          const char *token, uint64_t ms) {
    static int registered;
    char binary[PATH_MAX], cwd[PATH_MAX], url[64];
    const json_t *args = json_object_get(plan, "args");
    const char *prompt = json_string_value(json_object_get(plan, "prompt"));
    const char *effort = json_string_value(json_object_get(plan, "effort"));
    size_t count = json_array_size(args), argc = 0;
    if (cl.pid > 0)
        return "another Claude Code request is active";
    if (!prompt || !effort || !count)
        return "invalid Claude Code request";
    if (!cli_executable("claude", binary, sizeof binary))
        return "Claude Code is not installed; install it so that `claude` is on PATH";
    if (!getcwd(cwd, sizeof cwd))
        return "cannot read the working directory";

    const char *error = "could not prepare the Claude Code process";
    char **env = NULL, **argv = NULL;
    int secret = -1;
    cl.owner = getpid();
    for (int i = 0; i < HELD_MAX; i++)
        cl.held[i] = -1;
    if (!registered && atexit(claude_stop))
        goto end;
    registered = 1;
    if (!random_hex(cl.nonce, 8))
        goto end;
    if (json_is_true(json_object_get(plan, "tools")) && (!bind_tools(url, sizeof url) || !write_config(url)))
        goto end;
    argv = calloc(count + 4, sizeof *argv);
    env = claude_env(provider_env, effort, json_is_true(json_object_get(plan, "thinking")), proxy);
    if (!argv || !env)
        goto end;
    argv[argc++] = binary;
    for (size_t i = 0; i < count; i++) {
        const char *arg = json_string_value(json_array_get(args, i));
        if (!arg)
            goto end;
        argv[argc++] = (char *)arg;
    }
    if (*cl.config) {
        argv[argc++] = "--mcp-config";
        argv[argc++] = cl.config;
    }
    if (proxy && (secret = secret_pipe(proxy->placeholder)) < 0)
        goto end;
    size_t len = strlen(prompt);
    cl.writeq = malloc(len + 1);
    if (!cl.writeq)
        goto end;
    memcpy(cl.writeq, prompt, len);
    cl.writeq[len] = '\n';
    cl.left = len + 1;
    if (token)
        snprintf(cl.secret, sizeof cl.secret, "%s", token);
    if (!cli_spawn(cwd, argv, env, secret, &cl.pid, &cl.in, &cl.out, &cl.err)) {
        error = "could not start Claude Code";
        goto end;
    }
    cl.started = cl.active = clock_ms();
    cl.deadline = ms ? cl.started + ms : 0;
    flush_input();
    error = NULL;
end:
    drop(&secret);
    free(argv);
    claude_env_free(env);
    if (error)
        claude_stop();
    return error;
}

static void read_errors(void) {
    char chunk[2048];
    ssize_t n = read(cl.err, chunk, sizeof chunk);
    if (n < 0 && (errno == EINTR || errno == EAGAIN))
        return;
    if (n <= 0) {
        drop(&cl.err);
        return;
    }
    size_t size = (size_t)n;
    if (cl.tail_len + size > ERR_TAIL) {
        size_t cut = cl.tail_len + size - ERR_TAIL;
        memmove(cl.tail, cl.tail + cut, cl.tail_len - cut);
        cl.tail_len -= cut;
    }
    memcpy(cl.tail + cl.tail_len, chunk, size);
    cl.tail_len += size;
}

static size_t line_len(void) {
    char *p = cl.used > cl.scanned ? memchr(cl.buf + cl.scanned, '\n', cl.used - cl.scanned) : NULL;
    if (p)
        return (size_t)(p - cl.buf) + 1;
    cl.scanned = cl.used;
    return 0;
}

/* 1 after reading, 0 at end of output, -1 when one line is too long. */
static int read_output(void) {
    if (cl.used == cl.capacity) {
        size_t next = cl.capacity ? cl.capacity * 2 : 65536;
        char *grown = next > GPT_LIMIT ? NULL : realloc(cl.buf, next);
        if (!grown)
            return -1;
        cl.buf = grown;
        cl.capacity = next;
    }
    ssize_t n = read(cl.out, cl.buf + cl.used, cl.capacity - cl.used);
    if (n < 0 && (errno == EINTR || errno == EAGAIN))
        return 1;
    if (n <= 0)
        return 0;
    cl.used += (size_t)n;
    cl.active = clock_ms();
    return 1;
}

static uint64_t accept_request(void) {
    cl.client = accept4(cl.listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (cl.client < 0)
        return 3;
    /* A malformed or unauthorized request is dropped, never answered. */
    if (acp_http(cl.client, cl.key, &cl.incoming, &cl.received) != 1) {
        drop(&cl.client);
        return 3;
    }
    cl.active = clock_ms();
    return 6;
}

/* 1 deadline, 3 waiting, 4 key, 5 output line, 6 bridge request,
 * 8 no model response since launch, 9 output ended, 0 failure. */
uint64_t claude_step(int keyboard) {
    if (cl.pid <= 0)
        return 0;
    uint64_t now = clock_ms();
    if (!now)
        return 0;
    if (cl.deadline && now >= cl.deadline)
        return 1;
    if (line_len())
        return 5;
    if (cl.ended)
        return 9;
    if (!cl.progressed && now - cl.started >= STARTUP_MS)
        return 8;
    struct pollfd fds[] = {{keyboard ? 0 : -1, POLLIN, 0},
                           {cl.out, POLLIN, 0},
                           {cl.left ? cl.in : -1, POLLOUT, 0},
                           {cl.client < 0 ? cl.listener : -1, POLLIN, 0},
                           {cl.err, POLLIN, 0}};
    int wait = cl.deadline && cl.deadline - now < POLL_MS ? (int)(cl.deadline - now) : POLL_MS;
    if (poll(fds, 5, wait) < 0)
        return errno == EINTR ? 3 : 0;
    if (fds[2].revents)
        flush_input();
    if (fds[4].revents)
        read_errors();
    if (fds[1].revents) {
        int got = read_output();
        if (got < 0)
            return 0;
        if (!got) {
            cl.ended = 1;
            /* The last diagnostics can arrive just after stdout closes. */
            for (int i = 0; i < 10 && cl.err >= 0; i++) {
                struct pollfd err = {cl.err, POLLIN, 0};
                if (poll(&err, 1, 50) > 0)
                    read_errors();
            }
        }
    }
    if (fds[0].revents)
        return 4;
    if (line_len())
        return 5;
    return fds[3].revents ? accept_request() : 3;
}

static uint64_t set_note(char **slot, const uint8_t *data, size_t n) {
    char *copy = n ? strndup((const char *)data, n) : NULL;
    if (n && !copy)
        return 0;
    free(*slot);
    *slot = copy;
    return 1;
}

static int free_slot(void) {
    for (int i = 0; i < HELD_MAX; i++)
        if (cl.held[i] < 0)
            return i;
    return -1;
}

/* 4 and 8 save notes, 6 answers the current request, 7 holds it and returns its
 * slot plus one, 16 plus a slot delivers that call's result. */
uint64_t term_claude_send(uint64_t channel, const uint8_t *data, size_t n) {
    if (n > GPT_LIMIT || (n && memchr(data, 0, n)))
        return 0;
    if (channel == 8)
        return set_note(&session_note, data, n);
    if (cl.pid <= 0)
        return 0;
    if (channel == 4)
        return set_note(&cl.note, data, n);
    if (channel == 7) {
        int slot = free_slot();
        if (slot < 0 || cl.client < 0 || !acp_hold(cl.client))
            return 0;
        cl.held[slot] = cl.client;
        cl.client = -1;
        return (uint64_t)slot + 1;
    }
    int *fd = channel == 6 ? &cl.client
              : channel >= 16 && channel < 16 + HELD_MAX ? &cl.held[channel - 16]
                                                        : NULL;
    if (!fd || *fd < 0)
        return 0;
    char *text = n ? strndup((const char *)data, n) : strdup("");
    /* The child may have given up on a request. Its own output then says so. */
    if (text)
        (void)(channel == 6 ? acp_reply(*fd, text) : acp_event(*fd, text));
    drop(fd);
    cl.active = clock_ms();
    int ok = text != NULL;
    free(text);
    return (uint64_t)ok;
}

static uint64_t copy_out(const char *s, size_t n, uint8_t *out, size_t cap) {
    if (s && n && n <= cap)
        memcpy(out, s, n);
    return s ? n : 0;
}

/* 2 diagnostics, 3 nonce, 4 and 8 notes, 5 output line, 6 bridge request. A
 * result above cap means nothing was consumed. */
uint64_t term_claude_read(uint64_t kind, uint8_t *out, size_t cap) {
    if (kind == 8)
        return copy_out(session_note, session_note ? strlen(session_note) : 0, out, cap);
    if (cl.pid <= 0)
        return 0;
    if (kind == 2) {
        size_t secret = strlen(cl.secret);
        cl.tail[cl.tail_len] = 0;
        for (char *p; secret && (p = memmem(cl.tail, cl.tail_len, cl.secret, secret));)
            memset(p, '*', secret);
        return copy_out(cl.tail, cl.tail_len, out, cap);
    }
    if (kind == 3)
        return copy_out(cl.nonce, strlen(cl.nonce), out, cap);
    if (kind == 4)
        return copy_out(cl.note, cl.note ? strlen(cl.note) : 0, out, cap);
    if (kind == 5) {
        size_t n = line_len();
        if (!n || n - 1 > cap)
            return n ? n - 1 : 0;
        memcpy(out, cl.buf, n - 1);
        cl.used -= n;
        memmove(cl.buf, cl.buf + n, cl.used);
        cl.scanned = 0;
        return n - 1;
    }
    if (kind == 6 && cl.incoming) {
        size_t n = copy_out(cl.incoming, cl.received, out, cap);
        if (n <= cap) {
            free(cl.incoming);
            cl.incoming = NULL;
            cl.received = 0;
        }
        return n;
    }
    return 0;
}

/* 1 park between rounds, 2 the model responded, 3 milliseconds since the last
 * activity, 4 is a child parked, 5 no more input, 6 stop the child. */
uint64_t term_claude_control(uint64_t op) {
    if (op == 4)
        return (uint64_t)claude_is_parked();
    if (op == 6)
        claude_stop();
    if (cl.pid <= 0)
        return 0;
    switch (op) {
    case 1:
        cl.parked = 1;
        return 1;
    case 2:
        cl.progressed = 1;
        return 1;
    case 3: {
        uint64_t now = clock_ms();
        return now > cl.active ? now - cl.active : 0;
    }
    case 5:
        cl.closing = 1;
        if (!cl.left)
            drop(&cl.in);
        return 1;
    }
    return 0;
}

int claude_resume(uint64_t ms) {
    if (!claude_is_parked())
        return 0;
    cl.parked = 0;
    cl.active = clock_ms();
    cl.deadline = ms ? cl.active + ms : 0;
    return 1;
}
