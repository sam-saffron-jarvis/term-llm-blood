// Native transport storage boundary. Called from one Blood OS thread per client.
// No socket reads, writes, accepts, connects or HTTP framing in this adapter.
#include "internal/app/proxy/listener/native.h"
#include <errno.h>
#include <poll.h>
int proxy_tls_buffered(void);
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <openssl/crypto.h>
#include <signal.h>
#include <sys/stat.h>
static struct {
    Proxy p[4];
    pthread_mutex_t locks[4];
    pthread_mutex_t clients;
    int busy[1040];
    int fd[1040], peer[1040], slots;
    pthread_cond_t idle;
} native_host = {.clients = PTHREAD_MUTEX_INITIALIZER, .idle = PTHREAD_COND_INITIALIZER};
#include <stdatomic.h>
static _Atomic int stopping;
static _Atomic unsigned long long accepted_clients, upstream_connects;
static _Atomic int forced;
static _Thread_local unsigned client_slot;
static _Thread_local struct relay current_relay;
static _Thread_local size_t upstream_route;
static _Thread_local char *extra_reply;
// Oversize JSON control replies and classification bodies are copied once.
uint64_t term_proxy_copy_payload(uint8_t *dst, size_t n) {
    char *src = extra_reply ? extra_reply : current_relay.override;
    if (!src || strlen(src) != n)
        return 0;
    memcpy(dst, src, n);
    free(extra_reply);
    extra_reply = NULL;
    return 1;
}
static void stop_native_proxy(int sig) {
    (void)sig;
    stopping = 1;
}
uint64_t term_proxy_mode(void) {
    const char *v = getenv("TERM_PROXY_NATIVE");
    if (getenv("TERM_PROXY_SHARDS"))
        return v ? 2 : 0;
    return !v || !strcmp(v, "1") ? 1 : 2;
}
uint64_t term_proxy_native_init(const uint8_t *wire, size_t len) {
    umask(077);
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, stop_native_proxy);
    signal(SIGINT, stop_native_proxy);
    json_t *opts = json_loadb((char *)wire, len, JSON_REJECT_DUPLICATES, NULL);
    Proxy *p = native_host.p;
    p->limit = json_integer_value(json_object_get(opts, "concurrent"));
    p->timeout_ms = json_integer_value(json_object_get(opts, "timeout"));
    p->days = json_integer_value(json_object_get(opts, "days"));
    p->max_body = json_integer_value(json_object_get(opts, "body"));
    if (p->limit < 1 || p->limit > 1024 || p->max_body < 1 || p->timeout_ms < 1 ||
        strcmp(js_text(opts, "auth"), "bearer") || !proxy_init(p, opts) || !proxy_wal(p->db) ||
        !proxy_writer_init(p->db, p->days))
        return 0;
    native_host.slots = p->limit < 64 ? 80 : p->limit + 16;
    json_decref(opts);
    for (int i = 0; i < 4; i++)
        if (pthread_mutex_init(native_host.locks + i, NULL) || (i && !proxy_shard_clone(p + i, p)))
            return 0;
    for (int i = 0; i < native_host.slots; i++)
        native_host.fd[i] = native_host.peer[i] = -1;
    return native_host.slots;
}
uint64_t term_proxy_native_state(uint64_t op) {
    if (op == 0)
        return stopping != 0;
    if (op == 5)
        return forced;
    if (op == 1) {
        struct timespec until;
        clock_gettime(CLOCK_REALTIME, &until);
        until.tv_sec += 20;
        pthread_mutex_lock(&native_host.clients);
        for (int i = 0; i < native_host.slots; i++)
            if (native_host.fd[i] >= 0 && !native_host.busy[i])
                shutdown(native_host.fd[i], SHUT_RD);
        for (;;) {
            int busy = 0;
            for (int i = 0; i < native_host.slots; i++)
                busy += native_host.fd[i] >= 0;
            if (!busy)
                break;
            if (pthread_cond_timedwait(&native_host.idle, &native_host.clients, &until)) {
                forced = 1;
                for (int i = 0; i < native_host.slots; i++) {
                    if (native_host.fd[i] >= 0)
                        shutdown(native_host.fd[i], SHUT_RDWR);
                    if (native_host.peer[i] >= 0)
                        shutdown(native_host.peer[i], SHUT_RDWR);
                }
                break;
            }
        }
        pthread_mutex_unlock(&native_host.clients);
    }
    if (op == 2 && getenv("TERM_PROXY_BENCH") && !strcmp(getenv("TERM_PROXY_BENCH"), "1")) {
        fprintf(stderr, "P30:[%llu,%llu]\n", atomic_load(&accepted_clients), atomic_load(&upstream_connects));
    }
    if (op == 2)
        for (int i = 0; i < 4; i++) {
            Proxy *p = native_host.p + i;
            sqlite3_finalize(p->identity);
            sqlite3_close(p->db);
            json_decref(p->keys);
            json_decref(p->cfg);
            pthread_mutex_destroy(native_host.locks + i);
        }
    if (op == 3)
        return native_host.slots;
    if (op == 4)
        return native_host.p->max_body;
    if (op == 6)
        return native_host.p->timeout_ms;
    if (op == 7)
        return upstream_route;
    if (op == 8)
        return current_relay.override ? strlen(current_relay.override) : 0;
    if (op == 9)
        return current_relay.refusal_key != NULL;
    return 0;
}
uint64_t term_proxy_tune_socket(int32_t fd, uint64_t op) {
    if (op == 9 || op == 10) {
        pthread_mutex_lock(&native_host.clients);
        int active = !stopping;
        native_host.busy[client_slot] = active && op == 9;
        pthread_mutex_unlock(&native_host.clients);
        return active;
    }
    if (op == 11) {
        // A caller may have left while waiting for its durable admission or TLS.
#ifdef __APPLE__
        return term_mac_peer_closed(fd) == 0;
#else
        struct pollfd client = {fd, POLLRDHUP, 0};
        int n;
        do { n = poll(&client, 1, 0); } while (n < 0 && errno == EINTR);
        return n == 0;
#endif
    }
    if (op == 8) {
        // Wait for a reply or the downstream disconnect, whichever arrives first.
        // During shutdown, our own SHUT_RD must not abort outstanding streams.
        if (proxy_tls_buffered())
            return 1;
#ifdef __APPLE__
        for (;;) {
            int alone = stopping;
            int rc = term_mac_wait_input(fd, alone ? -1 : native_host.fd[client_slot], native_host.p->timeout_ms);
            if (!rc && !alone && stopping)
                continue;
            return rc;
        }
#else
        struct pollfd ready[2] = {{fd, POLLIN, 0}, {native_host.fd[client_slot], POLLRDHUP, 0}};
        for (;;) {
            int count = stopping ? 1 : 2;
            int rc = poll(ready, count, native_host.p->timeout_ms);
            if (rc < 0 && errno == EINTR)
                continue;
            if (!rc)
                return 2;
            if (rc < 0)
                return 0;
            if (count == 2 && ready[1].revents) {
                if (stopping)
                    continue;
                return 0;
            }
            return 1;
        }
#endif
    }
    if (op == 7) {
        struct pollfd idle = {fd, POLLIN, 0};
        if (poll(&idle, 1, 0) != 0)
            return 0;
        pthread_mutex_lock(&native_host.clients);
        int ok = !forced;
        if (ok)
            native_host.peer[client_slot] = fd;
        pthread_mutex_unlock(&native_host.clients);
        return ok;
    }
    if (op == 4) {
#ifdef __APPLE__
        // shutdown() leaves a listener accepting here. Replace it, keeping the number owned.
        int idle = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
        int replaced = idle >= 0 && dup3(idle, fd, O_CLOEXEC) == fd;
        if (idle >= 0)
            close(idle);
        return replaced;
#else
        shutdown(fd, SHUT_RDWR);
        return 1;
#endif
    }
    if (op == 2 || op == 3) {
        pthread_mutex_lock(&native_host.clients);
        if (op == 2) {
            free(extra_reply);
            extra_reply = NULL;
            native_host.busy[client_slot] = 0;
            native_host.fd[client_slot] = -1;
            pthread_cond_signal(&native_host.idle);
        } else
            native_host.peer[client_slot] = -1;
        pthread_mutex_unlock(&native_host.clients);
        return 1;
    }
    int on = 1, ms = op == 6 ? 2000 : op ? native_host.p->timeout_ms : 90000;
    struct timeval t = {ms / 1000, (ms % 1000) * 1000};
    if (setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on) ||
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof t) ||
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &t, sizeof t))
        return 0;
    if (op == 6)
        return 1;
    if (op) {
        pthread_mutex_lock(&native_host.clients);
        if (forced) {
            pthread_mutex_unlock(&native_host.clients);
            return 0;
        }
        native_host.peer[client_slot] = fd;
        pthread_mutex_unlock(&native_host.clients);
        upstream_connects++;
        return 1;
    }
    pthread_mutex_lock(&native_host.clients);
    int found = 0;
    if (!stopping)
        for (int i = 0; i < native_host.slots; i++)
            if (native_host.fd[i] < 0) {
                native_host.fd[i] = fd;
                client_slot = i;
                found = 1;
                break;
            }
    pthread_mutex_unlock(&native_host.clients);
    if (found)
        accepted_clients++;
    return found;
}
static void close_relay(struct relay *x) {
    proxy_forward_limit(x->caller, -1, x->p->limit);
    pthread_mutex_t *lock = native_host.locks + client_slot % 4;
    pthread_mutex_lock(lock);
    x->p->active--;
    pthread_mutex_unlock(lock);
    json_decref(x->meta);
    free(x->override);
    memset(x, 0, sizeof *x);
}
// status * 4294967296ULL + byte count; 100 indicates permission to forward.
uint64_t term_proxy_classify(const uint8_t *vb, size_t vn, const uint8_t *path, size_t pn,
                         const uint8_t *auth, size_t an, uint64_t caps, const uint8_t *body, size_t n,
                         uint8_t *out, size_t cap) {
    const uint64_t unit = 4294967296ULL;
    char verb[12] = {0}, target[1050] = {0}, token[4200] = {0}, hash[65];
    if (!pn || pn >= sizeof target || !vn || vn >= sizeof verb || an >= sizeof token ||
        memchr(path, 0, pn) || memchr(vb, 0, vn) || (an && memchr(auth, 0, an)))
        return 400 * unit;
    memcpy(verb, vb, vn);
    memcpy(target, path, pn);
    if (an)
        memcpy(token, auth, an);
    if (!strcmp(verb, "GET") && !strcmp(target, "/healthz")) {
        if (cap < 3)
            return 500 * unit;
        memcpy(out, "ok\n", 3);
        return 200 * unit + 3;
    }
    if (strncmp(token, "Bearer ", 7) || !token[7] || !proxy_digest(token + 7, hash))
        return 401 * unit;
    Proxy *p = native_host.p + client_slot % 4;
    pthread_mutex_t *lock = native_host.locks + client_slot % 4;
    int admin = !strncmp(target, "/_proxy/api/", 12);
    if (n > (admin ? 65536u : (size_t)p->max_body))
        return 413 * unit;
    json_t *input = n ? json_loadb((char *)body, n, JSON_REJECT_DUPLICATES, NULL) : NULL;
    int entity = !strcmp(verb, "POST") || !strcmp(verb, "PUT") || !strcmp(verb, "PATCH") ||
                 (admin && !strcmp(verb, "DELETE"));
    if ((entity && !json_is_object(input)) || (!entity && n)) {
        json_decref(input);
        return 400 * unit;
    }
    int code = 401;
    json_t *answer = NULL;
    size_t bytes = 0;
    struct relay *x = &current_relay;
    pthread_mutex_lock(lock);
    if (!strncmp(target, "/_proxy/api/", 12)) {
        if (!CRYPTO_memcmp(hash, p->admin, 64))
            answer = proxy_admin(p, verb, target, input, &code);
    } else {
        json_t *grants = db_caller_lookup(p->db, hash);
        if (grants) {
            code = 403;
            if (!strcmp(verb, "GET") && !strcmp(target, "/_proxy/client/v2/providers")) {
                answer = proxy_discovery(p->cfg, grants, p->rev, (unsigned)caps);
                code = answer ? 200 : 500;
            } else {
                size_t i;
                json_t *route;
                json_array_foreach(json_object_get(p->cfg, "routes"), i, route) {
                    const char *suffix = proxy_match(route, verb, target);
                    if (!suffix || !proxy_has(grants, js_text(route, "name")))
                        continue;
                    const char *key = js_text(
                        p->keys, js_text(json_object_get(json_object_get(route, "set_headers"),
                                                         "Authorization"),
                                         "secret"));
                    const char *url = js_text(route, "upstream"),
                               *profile = js_text(route, "profile"),
                               *model = js_text(route, "model");
                    size_t u = strlen(url), l = strlen(suffix), k = strlen(key);
                    if (!k || u + l + k + 2 > cap) {
                        code = 500;
                        break;
                    }
                    if (*model && !strcmp(verb, "POST") &&
                        ((!strcmp(profile, "openai-decisions") && !strcmp(suffix, "/decisions")) ||
                         (!strcmp(profile, "typesafe") && !strcmp(suffix, "/v1/systemone")))) {
                        code = proxy_model_override(model, (char *)body, n, &x->override);
                        if (code)
                            break;
                        if (x->override)
                            n = strlen(x->override);
                    }
                    x->p = p;
                    x->start = now();
                    x->tap = proxy_usage_mode(route) == 1 && strcmp(suffix, "/models");
                    code = admit(x, route, suffix, verb, n, hash);
                    if (code) {
                        json_decref(x->meta);
                        free(x->override);
                        memset(x, 0, sizeof *x);
                        break;
                    }
                    // Operator endpoint and validated path are NUL-delimited. Never stringify the
                    // key in Blood.
                    upstream_route = i + 1;
                    if (!strcmp(verb, "POST") && !strcmp(suffix, "/responses")) x->refusal_key = key;
                    code = 100;
                    bytes = u + l + k + 2;
                    memcpy(out, url, u + 1);
                    memcpy(out + u + 1, suffix, l + 1);
                    memcpy(out + u + l + 2, key, k);
                    break;
                }
            }
            json_decref(grants);
        }
    }
    pthread_mutex_unlock(lock);
    json_decref(input);
    if (answer) {
        bytes = json_dumpb(answer, (char *)out, cap, JSON_COMPACT);
        if (bytes > cap && bytes <= 32 * 1024 * 1024)
            extra_reply = json_dumps(answer, JSON_COMPACT);
        json_decref(answer);
        if (!bytes || (bytes > cap && !extra_reply))
            return 500 * unit;
    }
    if (code == 100) {
        if (!submit(x, 0)) {
            close_relay(x);
            return 503 * unit;
        }
        x->seq = x->op.seq;
    }
    return code * unit + bytes;
}
uint64_t term_proxy_finish_relay(uint64_t code, uint64_t kind, uint64_t count, const uint8_t *body,
                           size_t n) {
    struct relay *x = &current_relay;
    if (!x->meta)
        return 0;
    if (!kind && !count && !code) {
        x->first = now() - x->start;
        return 1;
    }
    x->sse = kind == 2;
    x->json = kind == 1;
    x->bytes = count;
    if (x->tap && n == count && n <= 4194304)
        x->sample = (char *)body;
    if (forced)
        code = 504;
    int ok = record(x, code >= 200 && code < 300, code);
    close_relay(x);
    return ok;
}

uint64_t term_proxy_refusal_wire(const uint8_t *body, size_t n, uint8_t *out, size_t cap) {
    char *wire = refusal_response((const char *)body, n, current_relay.refusal_key);
    size_t len = wire ? strlen(wire) : 0;
    if (len <= cap && len) memcpy(out, wire, len);
    free(wire);
    return len <= cap ? len : 0;
}
