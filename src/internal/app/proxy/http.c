#include "internal/sqliteutil/store.h"
#include "internal/app/proxy/shard/shard.h"
#include <unistd.h>
#include <fcntl.h>
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <event2/keyvalq_struct.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <openssl/crypto.h>
#include <signal.h>
#include <sys/stat.h>
static void reply(struct evhttp_request *r, int code, const char *s, const char *type) {
    struct evbuffer *b = evbuffer_new();
    if (!b) {
        evhttp_send_error(r, 500, NULL);
        return;
    }
    evbuffer_add(b, s, strlen(s));
    evhttp_add_header(evhttp_request_get_output_headers(r), "Content-Type", type);
    evhttp_send_reply(r, code, NULL, b);
    evbuffer_free(b);
}
void proxy_error(struct evhttp_request *r, int code) {
    reply(r, code, "{\"error\":\"proxy request unavailable or not permitted\"}",
          "application/json");
}
static void send_object(struct evhttp_request *r, int code, json_t *o) {
    char *s = o ? json_dumps(o, JSON_COMPACT) : NULL;
    json_decref(o);
    if (!s)
        proxy_error(r, code >= 400 ? code : 500);
    else
        reply(r, code, s, "application/json");
    free(s);
}
static json_t *read_object(struct evhttp_request *r) {
    struct evbuffer *b = evhttp_request_get_input_buffer(r);
    size_t n = evbuffer_get_length(b);
    const char *ct = evhttp_find_header(evhttp_request_get_input_headers(r), "Content-Type");
    if (!n || n > 65536 || !ct || strncasecmp(ct, "application/json", 16) ||
        (ct[16] && ct[16] != ';'))
        return NULL;
    return json_loadb((char *)evbuffer_pullup(b, -1), n, JSON_REJECT_DUPLICATES, NULL);
}
static void admin_api(Proxy *p, struct evhttp_request *r, const char *path, int method) {
    if (method == EVHTTP_REQ_GET && !strcmp(path, "state")) {
        json_t *rows = db_callers(p->db);
        return send_object(r, 200,
                           rows ? json_pack("{s:I,s:o,s:b,s:o,s:o}", "revision", (json_int_t)p->rev,
                                            "callers", rows, "bearer", 1, "config",
                                            proxy_state(p->cfg), "totals", proxy_usage_totals(p->db))
                                : NULL);
    }
    if (method == EVHTTP_REQ_GET) {
        size_t len = strcspn(path, "?");
        int download = len == 15 && !strncmp(path, "requests/export", 15);
        if (download || (len == 8 && !strncmp(path, "requests", 8))) {
            json_t *filters = pr_filters(path[len] ? path + len + 1 : "");
            if (!filters)
                return proxy_error(r, 400);
            json_t *page = pr_history(p->db, filters, download ? 1000 : 50);
            json_decref(filters);
            if (!page)
                return proxy_error(r, 500);
            if (download)
                evhttp_add_header(evhttp_request_get_output_headers(r), "Content-Disposition",
                                  "attachment; filename=proxy-requests.json");
            return send_object(r, 200, page);
        }
    }
    if (strcmp(path, "callers"))
        return proxy_error(r, 404);
    json_t *body = read_object(r), *response = NULL;
    int code = 400;
    if (method == EVHTTP_REQ_POST)
        response = proxy_issue(p, body, &code);
    else if (method == EVHTTP_REQ_DELETE && proxy_keys(body, "id")) {
        code = proxy_revoke(p, js_text(body, "id"));
        if (code == 200)
            response = json_pack("{s:b}", "ok", 1);
    }
    json_decref(body);
    send_object(r, code, response);
}
static void handle(struct evhttp_request *r, void *opaque) {
    Proxy *p = opaque;
    p->served++;
    struct bufferevent *bev = evhttp_connection_get_bufferevent(evhttp_request_get_connection(r));
    int enabled = 1;
    if (bev)
        setsockopt(bufferevent_getfd(bev), IPPROTO_TCP, TCP_NODELAY, &enabled, sizeof enabled);
    const char *path = evhttp_request_get_uri(r);
    int m = evhttp_request_get_command(r);
    struct evkeyvalq *h = evhttp_request_get_input_headers(r),
                     *out = evhttp_request_get_output_headers(r);
    evhttp_add_header(out, "Cache-Control", "no-store");
    evhttp_add_header(out, "X-Content-Type-Options", "nosniff");
    if (p->draining)
        return proxy_error(r, 503);
    if (m == EVHTTP_REQ_GET && !strcmp(path, "/healthz"))
        return reply(r, 200, "ok\n", "text/plain");
    if (evhttp_find_header(h, "Origin") || evhttp_find_header(h, "Sec-Fetch-Site"))
        return proxy_error(r, 403);
    const char *auth = NULL;
    char hash[65];
    for (struct evkeyval *k = h->tqh_first; k; k = k->next.tqe_next)
        if (!strcasecmp(k->key, "Authorization")) {
            if (auth)
                return proxy_error(r, 401);
            auth = k->value;
        }
    if (!auth || strncmp(auth, "Bearer ", 7) || !auth[7] || !proxy_digest(auth + 7, hash))
        return proxy_error(r, 401);
    if (!strncmp(path, "/_proxy/api/", 12)) {
        if (CRYPTO_memcmp(hash, p->admin, 64))
            return proxy_error(r, 401);
        return admin_api(p, r, path + 12, m);
    }
    json_t *grants = db_caller_lookup(p->db, hash);
    if (!grants)
        return proxy_error(r, 401);
    if (m == EVHTTP_REQ_GET && !strcmp(path, "/_proxy/client/v2/providers")) {
        unsigned caps = 0;
        for (struct evkeyval *k = h->tqh_first; k; k = k->next.tqe_next)
            if (!strcasecmp(k->key, PROXY_CAPABILITIES))
                caps |= proxy_discovery_caps(k->value, strlen(k->value));
        evhttp_add_header(out, "Vary", PROXY_CAPABILITIES);
        json_t *disc = proxy_discovery(p->cfg, grants, p->rev, caps);
        json_decref(grants);
        return send_object(r, 200, disc);
    }
    size_t i;
    json_t *route;
    json_array_foreach(json_object_get(p->cfg, "routes"), i, route) {
        const char *suffix = proxy_match(route, proxy_relay_verb(m), path);
        if (suffix && proxy_has(grants, js_text(route, "name"))) {
            json_decref(grants);
            return proxy_forward(p, r, route, suffix, proxy_relay_verb(m), hash);
        }
    }
    json_decref(grants);
    proxy_error(r, 403);
}
// The listener and all immutable state are prepared on the main thread. No libevent
// object is driven by multiple threads. A thread owns each connection until close.
static Proxy parts[8];
static int total;
uint64_t term_proxy(const uint8_t *wire, size_t n) {
    json_t *o = json_loadb((const char *)wire, n, JSON_REJECT_DUPLICATES, NULL);
    int port = json_integer_value(json_object_get(o, "port"));
    int ok = port >= 1 && port <= 65535 && !strcmp(js_text(o, "host"), "127.0.0.1") &&
             json_is_true(json_object_get(o, "health"));
    json_decref(o);
    return ok ? proxy_health(port) : 0;
}
static int build(Proxy *p, int listener, int index) {
    p->shard = index;
    p->stopfd = proxy_writer_event();
    if (p->stopfd < 0 || !(p->base = event_base_new()) || !(p->http = evhttp_new(p->base)))
        return 0;
    struct evhttp *server = p->http;
    evhttp_set_max_headers_size(server, 65536);
    evhttp_set_max_body_size(server, p->max_body > 65536 ? p->max_body : 65536);
    evhttp_set_timeout(server, 90);
    evhttp_set_allowed_methods(server, EVHTTP_REQ_GET | EVHTTP_REQ_POST | EVHTTP_REQ_DELETE |
                                           EVHTTP_REQ_HEAD | EVHTTP_REQ_PATCH | EVHTTP_REQ_PUT);
    int fd = fcntl(listener, F_DUPFD_CLOEXEC, 3);
    if (fd < 0 || !(p->listener = evhttp_accept_socket_with_handle(server, fd)) || !proxy_writer_box_init(p) ||
        !proxy_reactor_start(p))
        return 0;
    evhttp_set_gencb(server, handle, p);
    return 1;
}
uint64_t term_proxy_shards_init(const uint8_t *wire, size_t n) {
    json_t *opts = json_loadb((const char *)wire, n, JSON_REJECT_DUPLICATES, NULL);
    int port = json_integer_value(json_object_get(opts, "port"));
    total = proxy_shard_count();
    if (!total)
        fputs("Invalid TERM_PROXY_SHARDS: expected 1, 2, 4 or 8\n", stderr);
    if (!total || port < 1 || port > 65535 || strcmp(js_text(opts, "host"), "127.0.0.1"))
        return 0;
    signal(SIGPIPE, SIG_IGN);
    umask(077);
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK)
        return 0;
    Proxy *p = parts;
    p->limit = json_integer_value(json_object_get(opts, "concurrent"));
    p->timeout_ms = json_integer_value(json_object_get(opts, "timeout"));
    p->days = json_integer_value(json_object_get(opts, "days"));
    p->max_body = json_integer_value(json_object_get(opts, "body"));
    if (p->limit < 1 || p->limit > 1024 || p->timeout_ms < 1 || p->max_body < 1 || p->days < 1)
        return 0;
    int listener = proxy_shard_listener(port);
    if (listener < 0)
        return 0;
    if (strcmp(js_text(opts, "auth"), "bearer") || !proxy_init(p, opts) || !proxy_wal(p->db) ||
        !proxy_writer_init(p->db,0))
        return 9;
    json_decref(opts);
    for (int i = 0; i < total; i++) {
        if (i && !proxy_shard_clone(parts + i, p))
            return 0;
        if (!build(parts + i, listener, i))
            return 0;
    }
    close(listener);
    fprintf(stderr, "Proxy listening on http://127.0.0.1:%d (bearer, static routes)\n", port);
    return total;
}
uint64_t term_proxy_shards_halt(void) {
    for (int i = 0; i < total; i++)
        proxy_writer_notify(parts[i].stopfd);
    return 0;
}
uint64_t term_proxy_shard_run(uint64_t id) {
    if (id >= (uint64_t)total)
        return 0;
    Proxy *p = &parts[id];
    event_base_dispatch(p->base);
    if (!p->draining || p->active) {
        term_proxy_shards_halt();
        return 0;
    }
    return 3;
}
uint64_t term_proxy_shards_close(void) {
    proxy_shard_report(parts, total);
    for (int i = 0; i < total; i++) {
        Proxy *p = &parts[i];
        if (p->active)
            continue; // hard drain cutoff; late writer completions still own their boxes
        proxy_writer_box_free(p);
        proxy_reactor_stop(p);
        evhttp_free(p->http);
        event_base_free(p->base);
        close(p->stopfd);
        json_decref(p->cfg);
        json_decref(p->keys);
    }
    return 0;
}
