#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/llm/factory/provider.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#define SYSTEM_CA_FILE "/etc/ssl/cert.pem"
#define ACP_TEMP_ROOT "/private/tmp" /* /tmp is a symlink; the peer compares its cwd. */
#define NEUTRAL_TO_ROOT "../../../.."
#else
#define SYSTEM_CA_FILE "/etc/ssl/certs/ca-certificates.crt"
#define ACP_TEMP_ROOT "/tmp"
#define NEUTRAL_TO_ROOT "../../.."
#endif

extern int acp_profile(const char *, const char *, const char *);
extern int acp_neutral(const char *);
extern int acp_cleanup(const char *);
extern int acp_spawn(const char *, const char *, const char *, const char *, char *const[], pid_t *,
                     int *, int *);
extern void acp_reap(pid_t);
extern int acp_version(const char *, const char *, char *const[]);
extern int acp_http(int, const char *, char **, size_t *);
extern int acp_reply(int, const char *);
extern int acp_meta(json_t *, const char *);

// Command scoped. The provider loop permits only one foreground transfer.
static struct {
    char root[64], neutral[128], key[65], nonce[33];
    char *buf, *writeq, *incoming;
    size_t used, scanned, left, at, received, total;
    int listener, client, in, out;
    pid_t pid;
    uint64_t deadline;
} ac = {.listener = -1, .client = -1, .in = -1, .out = -1};
static uint64_t clock_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t))
        return UINT64_MAX;
    return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static int hexrandom(char *out, size_t len) {
    unsigned char x[32];
    if (len > sizeof x || getrandom(x, len, 0) != (ssize_t)len)
        return 0;
    for (size_t i = 0; i < len; i++)
        snprintf(out + 2 * i, 3, "%02x", x[i]);
    explicit_bzero(x, sizeof x);
    return 1;
}
static int bind_tools(char *url, size_t cap) {
    struct sockaddr_in sa = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t len = sizeof sa;
    ac.listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (ac.listener < 0 || bind(ac.listener, (void *)&sa, sizeof sa) || listen(ac.listener, 4) ||
        getsockname(ac.listener, (void *)&sa, &len) || !hexrandom(ac.key, 32))
        return 0;
    snprintf(url, cap, "http://127.0.0.1:%u/mcp", ntohs(sa.sin_port));
    return 1;
}
static void drop(int *fd) {
    if (*fd >= 0)
        close(*fd);
    *fd = -1;
}
void acp_stop(void) {
    drop(&ac.listener);
    drop(&ac.client);
    drop(&ac.in);
    drop(&ac.out);
    if (ac.pid > 0)
        acp_reap(ac.pid);
    free(ac.buf);
    free(ac.writeq);
    free(ac.incoming);
    if (*ac.root)
        acp_cleanup(ac.root);
    explicit_bzero(&ac, sizeof ac);
    ac.listener = ac.client = ac.in = ac.out = -1;
}
static const char *val(json_t *doc, const char *name) {
    json_t *v = json_object_get(doc, name);
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : "";
}
static int private_file(const char *path, const char *data, size_t len) {
    int f = open(path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (f < 0)
        return 0;
    while (len) {
        ssize_t n = write(f, data, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            close(f);
            return 0;
        }
        len -= n;
        data += n;
    }
    return !close(f);
}
// Only ephemeral, proxy-issued vault placeholders are valid in delegated mode.
// Never inspect local account data or install a CA into a shared trust store.
static int placeholder(const char *s, const char *prefix) {
    size_t n = strlen(prefix);
    if (strncmp(s, prefix, n))
        return 0;
    s += n;
    return strlen(s) == 43 &&
           strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == 43 &&
           strchr("AEIMQUYcgkosw048", s[42]);
}
static int private_binding(json_t *doc, const char *home, const char *ca) {
    const char *access = val(doc, "access_placeholder"), *refresh = val(doc, "refresh_placeholder");
    json_int_t ttl = json_integer_value(json_object_get(doc, "expires_in"));
    if (!placeholder(access, "agy-access-tlv2-") || !placeholder(refresh, "agy-refresh-tlv2-") ||
        ttl < 1 || ttl > 3600)
        return 0;
    if (json_object_get(doc, "scopes")) {
        if (!json_is_string(json_object_get(doc, "scopes")))
            return 0;
        const char *s = val(doc, "scopes");
        for (size_t i = 0; s[i]; i++)
            if (s[i] == ' ' ? !i || !s[i + 1] || s[i + 1] == ' '
                            : s[i] < '!' || s[i] > '~' || s[i] == '"' || s[i] == '\\')
                return 0;
    }
    const char *cert = val(doc, "certificate_pem");
    FILE *system = fopen(SYSTEM_CA_FILE, "re");
    if (!system)
        return 0;
    char *bundle = malloc(2097152 + strlen(cert) + 3);
    if (!bundle) {
        fclose(system);
        return 0;
    }
    size_t n = fread(bundle, 1, 2097152, system);
    int valid = n && feof(system) && !ferror(system);
    fclose(system);
    memcpy(bundle + n, "\n", 1);
    memcpy(bundle + n + 1, cert, strlen(cert));
    valid = valid && private_file(ca, bundle, n + 1 + strlen(cert));
    free(bundle);
    if (!valid)
        return 0;
    char file[256], expiry[40];
    time_t t = time(NULL) + ttl;
    struct tm utc;
    if (!gmtime_r(&t, &utc) || !strftime(expiry, sizeof expiry, "%Y-%m-%dT%H:%M:%SZ", &utc))
        return 0;
    snprintf(file, sizeof file, "%s/.gemini", home);
    if (mkdir(file, 0700))
        return 0;
    snprintf(file, sizeof file, "%s/.gemini/antigravity-cli", home);
    if (mkdir(file, 0700))
        return 0;
    snprintf(file, sizeof file, "%s/.gemini/antigravity-cli/antigravity-oauth-token", home);
    json_t *record = json_pack("{s:s,s:{s:s,s:s,s:s,s:s,s:i}}", "auth_method", "consumer", "token",
                               "access_token", access, "refresh_token", refresh, "token_type", "Bearer",
                               "expiry", expiry, "expires_in", (int)ttl);
    char *bytes = record ? json_dumps(record, JSON_COMPACT) : NULL;
    json_decref(record);
    if (!bytes)
        return 0;
    valid = private_file(file, bytes, strlen(bytes));
    explicit_bzero(bytes, strlen(bytes));
    free(bytes);
    return valid;
}
int cli_executable(const char *name, char *path, size_t cap) {
    const char *s = getenv("PATH");
    if (!s)
        return 0;
    for (; *s;) {
        const char *end = strchrnul(s, ':');
        size_t n = end - s;
        if (n && n + strlen(name) + 2 <= cap && *s == '/') {
            snprintf(path, cap, "%.*s/%s", (int)n, s, name);
            struct stat st;
            if (!stat(path, &st) && S_ISREG(st.st_mode) && !access(path, X_OK))
                return 1;
        }
        s = *end ? end + 1 : end;
    }
    return 0;
}
// A delegated worker never inherits a personal HOME, keyring, ambient proxy or
// workspace. The system trust bundle is augmented for this one process only.
int acp_launch(json_t *doc, const char *root, const char *token, int tools, uint64_t deadline) {
    char url[128] = "", binary[PATH_MAX], profile[128], home[128], ca[128], app[PATH_MAX];
    char *env[48] = {0}, *connect = NULL;
    int count = 0, ok = 0;
    if (ac.pid || !cli_executable("agy", binary, sizeof binary) || clock_ms() >= deadline)
        return 0;
    char tmp[] = ACP_TEMP_ROOT "/tb-agy-XXXXXX";
    if (!mkdtemp(tmp))
        return 0;
    strcpy(ac.root, tmp);
    ac.deadline = deadline;
    snprintf(ac.neutral, sizeof ac.neutral, "%s/neutral", tmp);
    snprintf(profile, sizeof profile, "%s/profile", tmp);
    snprintf(home, sizeof home, "%s/home", tmp);
    snprintf(ca, sizeof ca, "%s/roots.pem", tmp);
    if (!hexrandom(ac.nonce, 16) || (tools && !bind_tools(url, sizeof url)) ||
        !acp_profile(tmp, url, ac.key) || !acp_neutral(tmp))
        goto end;
#define ADD(...)                                                                                       \
    do {                                                                                               \
        if (count >= 47 || asprintf(&env[count], __VA_ARGS__) < 0)                                     \
            goto end;                                                                                  \
        count++;                                                                                       \
    } while (0)
    const char *pass[] = {"PATH",     "TERM", "LANG",     "LANGUAGE", "LC_ALL",
                          "LC_CTYPE", "TZ",   "NO_COLOR", NULL};
    for (int i = 0; pass[i]; i++)
        if (getenv(pass[i]))
            ADD("%s=%s", pass[i], getenv(pass[i]));
    ADD("BROWSER=/bin/false");
    if (doc) {
        const char *sep = strstr(root, "://");
        if (!sep || !token || !*token)
            goto end;
        const char *host = sep + 3, *endhost = strchrnul(host, '/');
        char origin[2048];
        if (endhost - root >= (int)sizeof origin)
            goto end;
        snprintf(origin, sizeof origin, "%.*s", (int)(endhost - root), root);
        if (!acp_meta(doc, origin) || mkdir(home, 0700) || !private_binding(doc, home, ca))
            goto end;
        char *escaped = curl_easy_escape(NULL, token, 0);
        if (!escaped)
            goto end;
        int len = asprintf(&connect, "%.*s%s:%s@%.*s", (int)(host - root), root, val(doc, "route"),
                           escaped, (int)(endhost - host), host);
        explicit_bzero(escaped, strlen(escaped));
        curl_free(escaped);
        if (len < 0) {
            connect = NULL;
            goto end;
        }
        ADD("HOME=%s", home);
        ADD("XDG_CONFIG_HOME=%s/.config", home);
        ADD("XDG_DATA_HOME=%s/.local/share", home);
        ADD("XDG_STATE_HOME=%s/.local/state", home);
        ADD("XDG_RUNTIME_DIR=%s/runtime", home);
        ADD("XDG_CACHE_HOME=%s/.cache", home);
        ADD("DBUS_SESSION_BUS_ADDRESS=");
        ADD("HTTPS_PROXY=%s", connect);
        ADD("https_proxy=%s", connect);
        ADD("HTTP_PROXY=%s", connect);
        ADD("http_proxy=%s", connect);
        ADD("NO_PROXY=127.0.0.1,localhost,::1");
        ADD("no_proxy=127.0.0.1,localhost,::1");
        ADD("SSL_CERT_FILE=%s", ca);
        ADD("NODE_EXTRA_CA_CERTS=%s", ca);
        strcpy(app, "../home/.gemini/antigravity-cli");
        if (!acp_version(binary, ac.neutral, env))
            goto end;
    } else {
        const char *personal = getenv("HOME"), *state = getenv("XDG_STATE_HOME");
        if (!personal || *personal != '/')
            goto end;
        ADD("HOME=%s", personal);
        const char *keys[] = {"XDG_CONFIG_HOME",
                              "XDG_DATA_HOME",
                              "XDG_STATE_HOME",
                              "XDG_RUNTIME_DIR",
                              "XDG_CACHE_HOME",
                              "DBUS_SESSION_BUS_ADDRESS",
                              NULL};
        for (int i = 0; keys[i]; i++)
            if (getenv(keys[i]))
                ADD("%s=%s", keys[i], getenv(keys[i]));
        if (!state || !*state)
            state = NULL;
        if ((state && *state != '/') ||
            snprintf(app, sizeof app, NEUTRAL_TO_ROOT "%s%s/term-llm/agy-safe/home/.gemini/antigravity-cli",
                     state ? state : personal, state ? "" : "/.local/state") >= (int)sizeof app)
            goto end;
    }
#undef ADD
    ac.buf = malloc(GPT_LIMIT + 1);
    if (!ac.buf || clock_ms() >= deadline)
        goto end;
    ok = acp_spawn(binary, ac.neutral, profile, app, env, &ac.pid, &ac.in, &ac.out);
end:
    if (connect) {
        explicit_bzero(connect, strlen(connect));
        free(connect);
    }
    for (int i = 0; i < count; i++) {
        explicit_bzero(env[i], strlen(env[i]));
        free(env[i]);
    }
    if (!ok)
        acp_stop();
    return ok;
}

// 3/4: existing provider poll and keyboard states. 5/6: complete ACP/MCP
// frame. Requests carry data only; OS bindings never execute proposed tools.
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
static int flush_acp(void) {
    if (!ac.left)
        return 1;
    ssize_t n = pipe_write(ac.in, ac.writeq + ac.at, ac.left);
    if (n < 0)
        return errno == EINTR || errno == EAGAIN;
    if (!n)
        return 0;
    ac.at += n;
    ac.left -= n;
    if (!ac.left) {
        free(ac.writeq);
        ac.writeq = NULL;
        ac.at = 0;
    }
    return 1;
}
uint64_t term_acp_send(uint64_t channel, const uint8_t *line, size_t n) {
    if (ac.pid <= 0 || n > GPT_LIMIT || (n && memchr(line, 0, n)))
        return 0;
    if (channel == 6) {
        if (ac.client < 0)
            return 0;
        char *s = n ? strndup((const char *)line, n) : strdup("");
        int ok = s && acp_reply(ac.client, s);
        free(s);
        drop(&ac.client);
        return ok;
    }
    if (channel != 5 || !n || ac.left || memchr(line, '\n', n))
        return 0;
    ac.writeq = malloc(n + 1);
    if (!ac.writeq)
        return 0;
    memcpy(ac.writeq, line, n);
    ac.writeq[n] = '\n';
    ac.left = n + 1;
    return flush_acp();
}
static size_t line_len(void) {
    char *p = memchr(ac.buf + ac.scanned, '\n', ac.used - ac.scanned);
    if (p)
        return p - ac.buf + 1;
    ac.scanned = ac.used;
    return 0;
}
uint64_t acp_step(int keyboard) {
    if (ac.pid <= 0)
        return 0;
    uint64_t now = clock_ms();
    if (now >= ac.deadline)
        return 1;
    if (!ac.left && line_len())
        return 5;
    struct pollfd fds[] = {{keyboard ? 0 : -1, POLLIN, 0},
                           {ac.out, POLLIN, 0},
                           {ac.left ? ac.in : -1, POLLOUT, 0},
                           {ac.listener, POLLIN, 0}};
    int n = poll(fds, 4, ac.deadline - now < 40 ? (int)(ac.deadline - now) : 40);
    if (n < 0)
        return errno == EINTR ? 3 : 0;
    if (fds[0].revents)
        return 4;
    if (fds[2].revents && !flush_acp())
        return 0;
    if (fds[1].revents) {
        ssize_t r = read(ac.out, ac.buf + ac.used, GPT_LIMIT - ac.used);
        if (r < 0)
            return errno == EINTR || errno == EAGAIN ? 3 : 0;
        if (!r || (ac.total += (size_t)r) > 64 * 1024 * 1024)
            return 0;
        ac.used += r;
        if (!ac.left && line_len())
            return 5;
    }
    if (fds[3].revents && !ac.left) {
        if (ac.client >= 0)
            return 0;
        ac.client = accept4(ac.listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (ac.client < 0)
            return errno == EAGAIN || errno == EINTR ? 3 : 0;
        int parsed = acp_http(ac.client, ac.key, &ac.incoming, &ac.received);
        if (parsed == 2) {
            drop(&ac.client);
            return 3;
        }
        if (!parsed || !ac.incoming || !ac.received || ac.received > GPT_LIMIT)
            return 7;
        return 6;
    }
    return 3;
}
uint64_t term_acp_read(uint64_t kind, uint8_t *out, size_t cap) {
    if (ac.pid <= 0)
        return 0;
    if (kind == 5) {
        size_t n = line_len();
        if (n <= 1 || n - 1 > cap)
            return n ? n - 1 : 0;
        if (memchr(ac.buf, 0, n))
            return 0;
        memcpy(out, ac.buf, n - 1);
        ac.used -= n;
        memmove(ac.buf, ac.buf + n, ac.used);
        ac.scanned = 0;
        return n - 1;
    }
    if (kind == 6) {
        size_t n = ac.received;
        if (!ac.incoming || n > cap)
            return n;
        memcpy(out, ac.incoming, n);
        free(ac.incoming);
        ac.incoming = NULL;
        ac.received = 0;
        return n;
    }
    char path[PATH_MAX];
    const char *s = kind == 1   ? ac.neutral
                    : kind == 2 ? getcwd(path, sizeof path)
                    : kind == 3 ? ac.nonce
                                : NULL;
    if (!s || strlen(s) > cap)
        return 0;
    memcpy(out, s, strlen(s));
    return strlen(s);
}
