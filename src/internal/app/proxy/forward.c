#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/app/proxy/ledger/writer.h"
#include "internal/llm/providers/responses/responses.h"
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <sys/socket.h>
// All callbacks on one event base. No response data is persisted. Each relay
// owns one easy handle. The engine, socket events and connection pool outlive it.
struct relay {
    Proxy *p;
    struct evhttp_request *r;
    CURL *easy;
    struct curl_slist *headers;
    struct event *deadline, *retry;
    int attached, started, sse, json, local, tap, timeout;
    char *sample, *override, *refusal_body;
    const char *refusal_key;
    size_t refusal_len;
    int refusal_complete;
    size_t cap, bytes;
    char caller[192], id[40];
    long long seq, start, first, activity;
    json_t *meta;
    ProxyWriteOp op;
    int waiting, result;
    long status;
};
// Preserve only the structured Responses refusal. The static proxy still
// redacts unrelated upstream error bodies, and never exposes its bearer.
enum { REFUSAL_BODY_MAX = 64 * 1024 };
static char *refusal_response(const char *body, size_t n, const char *key) {
    if (!key || !n || n > REFUSAL_BODY_MAX) return NULL;
    json_t *refusal = gpt_responses_http_refusal(body, n);
    if (!refusal) return NULL;
    gpt_refusal_redact(refusal, key);
    json_t *payload = json_pack("{s:{s:s,s:s}}", "error", "code", js_text(refusal, "code"),
                                "message", js_text(refusal, "explanation"));
    json_decref(refusal);
    char *wire = json_dumps(payload, JSON_COMPACT);
    json_decref(payload);
    return wire;
}

static long long millis(clockid_t clk) {
    struct timespec t;
    clock_gettime(clk, &t);
    return (long long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static long long now(void) { return millis(CLOCK_MONOTONIC); }
static sqlite3_stmt *stmt(Proxy *p, sqlite3_stmt **slot, const char *sql) {
    if (!*slot && sqlite3_prepare_v2(p->db, sql, -1, slot, NULL) != SQLITE_OK)
        return NULL;
    return *slot;
}
static void clear(sqlite3_stmt *s) {
    sqlite3_reset(s);
    sqlite3_clear_bindings(s);
}
// Money records are independent of request-retention policy. The only static
// billing modes enabled here are explicitly local and unspecified. Unknown
// is never a price. Write a pair in one transaction, including at admission.
static int evidence(struct relay *x, int final) {
    const char *billing = x->local ? "local" : "unspecified";
    json_t *m;
    if (!final)
        m = json_pack(
            "{s:s,s:s,s:s}", "billing", billing, "kind", "unmeasured", "reason",
            "In flight or outcome unknown; usage and any provider charge are not yet known.");
    else if (x->local)
        m = json_pack("{s:s,s:s}", "billing", billing, "kind", "none");
    else
        m = json_pack("{s:s,s:s,s:s}", "billing", billing, "kind", "unspecified", "reason",
                      "Tell us how this provider is billed; excluded from spending.");
    return m && !json_object_set_new(x->meta, "money", m);
}
static void delivered(ProxyWriteOp *op);
// Native workers wait off the network reactor; wake each only after its batch commits.
struct native_ack {
    pthread_mutex_t mutex;
    pthread_cond_t wake;
    int done;
};
static void acknowledged(ProxyWriteOp *op) {
    struct native_ack *a = op->owner;
    pthread_mutex_lock(&a->mutex);
    a->done = 1;
    pthread_cond_signal(&a->wake);
    pthread_mutex_unlock(&a->mutex);
}
static int submit(struct relay *x, int final) {
    ProxyWriteOp *o = &x->op;
    *o = (ProxyWriteOp){.owner = x,
                 .ready = delivered,
                 .box = x->p->box,
                 .id = x->id,
                 .caller = x->caller,
                 .route = js_text(x->meta, "route"),
                 .path = js_text(x->meta, "path"),
                 .method = js_text(x->meta, "method"),
                 .seq = x->seq,
                 .started = json_integer_value(json_object_get(x->meta, "started")),
                 .outcome = js_text(x->meta, "outcome"),
                 .final = final,
                 .text = json_dumps(x->meta, JSON_COMPACT),
                 .wire = proxy_charge_record(x->meta)};
    if (!o->text || !o->wire) {
        free(o->text);
        free(o->wire);
        return 0;
    }
    if (!o->box) {
        struct native_ack a = {.mutex = PTHREAD_MUTEX_INITIALIZER,
                               .wake = PTHREAD_COND_INITIALIZER};
        o->owner = &a;
        o->ready = acknowledged;
        pthread_mutex_lock(&a.mutex);
        proxy_writer_enqueue(o);
        while (!a.done)
            pthread_cond_wait(&a.wake, &a.mutex);
        pthread_mutex_unlock(&a.mutex);
        pthread_cond_destroy(&a.wake);
        pthread_mutex_destroy(&a.mutex);
        free(o->text);
        free(o->wire);
        return o->ok;
    }
    x->waiting = 1;
    proxy_writer_enqueue(o);
    return 1;
}
static int admit(struct relay *x, json_t *route, const char *path, const char *method, size_t n,
                 const char *hash) {
    Proxy *p = x->p;
    sqlite3_stmt *s =
        stmt(p, &p->identity, "SELECT id,name FROM callers WHERE hash=? AND revoked=0");
    if (!s)
        return 503;
    sqlite3_bind_text(s, 1, hash, -1, SQLITE_STATIC);
    if (sqlite3_step(s) != SQLITE_ROW || sqlite3_column_bytes(s, 0) > 191) {
        clear(s);
        return 403;
    }
    const char *name = js_text(route, "name");
    snprintf(x->caller, sizeof x->caller, "%s", sqlite3_column_text(s, 0));
    if (js_id("req_", x->id)) {
        clear(s);
        return 503;
    }
    long long started = millis(CLOCK_REALTIME);
    x->meta = json_pack("{s:s,s:I,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:I,s:I}", "id", x->id, "started",
                        (json_int_t)started, "caller_id", x->caller, "caller_name",
                        (const char *)sqlite3_column_text(s, 1), "route", name, "method", method,
                        "path", path, "outcome", "unknown", "provider_id",
                        js_text(route, "provider"), "local_prefix", js_text(route, "local_prefix"),
                        "revision", (json_int_t)p->rev, "sent", (json_int_t)n);
    clear(s);
    x->local = !strcmp(js_text(route, "billing"), "local");
    if (!x->meta || !evidence(x, 0) || !proxy_forward_limit(x->caller, 1, p->limit))
        return 503;
    p->active++;
    return 0;
}
static json_t *usage(struct relay *x) {
    if (!x->sample || !x->bytes)
        return NULL;
    if (x->sse)
        return proxy_stream_usage(x->sample, x->bytes);
    if (!x->json)
        return NULL;
    json_t *body = json_loadb(x->sample, x->bytes, JSON_REJECT_DUPLICATES, NULL);
    if (!body)
        return NULL;
    json_t *u = proxy_gemini_usage(body);
    if (!u)
        u = proxy_anthropic_usage(body);
    if (!u)
        u = proxy_ollama_usage(body);
    if (!u)
        u = pr_usage(body);
    json_decref(body);
    return u;
}
static int record(struct relay *x, int ok, long status) {
    if (!evidence(x, 1))
        return 0;
    json_object_set_new(x->meta, "seq", json_integer(x->seq));
    const char *result = ok ? "complete" : "error";
    json_object_set_new(x->meta, "outcome", json_string(result));
    json_object_set_new(x->meta, "status", json_integer(status));
    json_object_set_new(x->meta, "received", json_integer(x->bytes));
    json_object_set_new(x->meta, "ended", json_integer(millis(CLOCK_REALTIME)));
    json_object_set_new(x->meta, "total_ms", json_integer(now() - x->start));
    if (x->bytes)
        json_object_set_new(x->meta, "first_byte_ms", json_integer(x->first));
    json_t *u = ok ? usage(x) : NULL;
    if (u)
        json_object_set_new(x->meta, "usage", json_pack("{s:o}", "usage", u));
    return submit(x, 1);
}
static int begin(struct relay *x, long status) {
    if (!x->r || status < 200 || status >= 300)
        return 0;
    char *ct = NULL;
    curl_easy_getinfo(x->easy, CURLINFO_CONTENT_TYPE, &ct);
    const char *type = proxy_content_type(ct);
    x->sse = !strcmp(type, "text/event-stream");
    x->json = !strcmp(type, "application/json");
    evhttp_add_header(evhttp_request_get_output_headers(x->r), "Content-Type", type);
    evhttp_send_reply_start(x->r, status, NULL);
    x->started = 1;
    return 1;
}
static void respond(struct relay *x, int ok, long status);
static void finish(struct relay *x, int ok) {
    if (x->waiting)
        return;
    Proxy *p = x->p;
    long status = 0;
    if (x->easy)
        curl_easy_getinfo(x->easy, CURLINFO_RESPONSE_CODE, &status);
    if (x->attached)
        proxy_reactor_remove(p, x->easy);
    if (!x->r || status < 200 || status >= 300)
        ok = 0;
    if (x->timeout)
        status = 504;
    x->attached = 0;
    if (x->deadline)
        event_del(x->deadline);
    if (x->retry)
        event_del(x->retry);
    x->result = ok;
    x->status = status;
    if (!x->seq)
        return respond(x, 0, 503);
    if (!record(x, ok, status))
        respond(x, 0, 503);
}
static void respond(struct relay *x, int ok, long status) {
    Proxy *p = x->p;
    if (x->r) {
        struct evhttp_connection *conn = evhttp_request_get_connection(x->r);
        evhttp_connection_set_closecb(conn, NULL, NULL);
        if (ok && (x->started || begin(x, status)))
            evhttp_send_reply_end(x->r);
        else if (x->started) {
            // Truncated upstream must not become an apparently complete chunked response.
            evhttp_connection_free(conn);
        } else {
            char *refusal = x->refusal_complete && x->status == status && status >= 400 && status < 600 ?
                refusal_response(x->refusal_body, x->refusal_len, x->refusal_key) : NULL;
            struct evbuffer *buf = refusal ? evbuffer_new() : NULL;
            if (buf && !evbuffer_add(buf, refusal, strlen(refusal))) {
                evhttp_add_header(evhttp_request_get_output_headers(x->r), "Content-Type", "application/json");
                evhttp_send_reply(x->r, (int)status, NULL, buf);
            } else proxy_error(x->r, status >= 400 && status < 600 ? (int)status : 502);
            if (buf) evbuffer_free(buf);
            free(refusal);
        }
    }
    if (x->deadline)
        event_free(x->deadline);
    if (x->retry)
        event_free(x->retry);
    if (x->easy)
        curl_easy_cleanup(x->easy);
    curl_slist_free_all(x->headers);
    proxy_forward_limit(x->caller, -1, p->limit);
    p->active--;
    json_decref(x->meta);
    free(x->sample);
    free(x->override);
    free(x->refusal_body);
    free(x);
    proxy_reactor_drained(p);
}
void proxy_relay_done(CURL *easy, CURLcode code) {
    struct relay *x = NULL;
    curl_easy_getinfo(easy, CURLINFO_PRIVATE, &x);
    if (x) {
        x->refusal_complete = code == CURLE_OK;
        if (code == CURLE_OPERATION_TIMEDOUT)
            x->timeout = 1;
        finish(x, code == CURLE_OK);
    }
}
static void disconnected(struct evhttp_connection *conn, void *arg) {
    (void)conn;
    struct relay *x = arg;
    x->r = NULL;
    if (!x->waiting)
        event_active(x->deadline, EV_TIMEOUT, 1);
}
static int schedule(struct relay *x) {
    long long ms = x->p->timeout_ms - (now() - x->activity);
    if (ms <= 0)
        return -1;
    struct timeval t = {ms / 1000, (ms % 1000) * 1000};
    return evtimer_add(x->deadline, &t);
}
static void delivered(ProxyWriteOp *o) {
    struct relay *x = o->owner;
    x->waiting = 0;
    if (!o->ok)
        return respond(x, 0, 503);
    if (o->final)
        return respond(x, x->result, x->status);
    x->seq = o->seq;
    if (!x->r || schedule(x) || !proxy_reactor_submit(x->p, x->easy))
        return finish(x, 0);
    x->attached = 1;
}
static void expired(evutil_socket_t fd, short events, void *arg) {
    (void)fd;
    (void)events;
    struct relay *x = arg;
    if (!x->r)
        return finish(x, 0);
    if (schedule(x)) {
        x->timeout = 1;
        finish(x, 0);
    }
}
static int retry_later(struct relay *x) {
    struct timeval t = {0, 2000};
    return evtimer_add(x->retry, &t);
}
static void resume(evutil_socket_t fd, short events, void *arg) {
    (void)fd;
    (void)events;
    struct relay *x = arg;
    if (!x->r)
        return finish(x, 0);
    if (pr_wait(x->r)) {
        if (retry_later(x))
            finish(x, 0);
        return;
    }
    if (curl_easy_pause(x->easy, CURLPAUSE_CONT) != CURLE_OK)
        finish(x, 0);
}
static size_t receive(char *data, size_t unit, size_t count, void *arg) {
    struct relay *x = arg;
    size_t len = unit * count;
    long status = 0;
    if (!x->r || x->bytes > SIZE_MAX - len)
        return 0;
    if (!x->started) {
        curl_easy_getinfo(x->easy, CURLINFO_RESPONSE_CODE, &status);
        if (!begin(x, status)) {
            if (!x->refusal_key || status < 400 || status >= 600 || len > REFUSAL_BODY_MAX - x->refusal_len)
                return 0;
            if (!x->refusal_body) x->refusal_body = malloc(REFUSAL_BODY_MAX);
            if (!x->refusal_body) return 0;
            memcpy(x->refusal_body + x->refusal_len, data, len);
            x->refusal_len += len;
            x->activity = now();
            return len;
        }
    }
    if (pr_wait(x->r))
        return retry_later(x) ? 0 : CURL_WRITEFUNC_PAUSE;
    x->activity = now();
    if (!x->bytes)
        x->first = x->activity - x->start;
    struct evbuffer *buf = evbuffer_new();
    if (!buf)
        return 0;
    if (evbuffer_add(buf, data, len)) {
        evbuffer_free(buf);
        return 0;
    }
    evhttp_send_reply_chunk(x->r, buf);
    evbuffer_free(buf);
    if (x->tap && (x->sse || x->json)) {
        size_t need = x->bytes + len;
        if (need > x->cap && need <= 4194304) {
            size_t cap = x->cap ? x->cap : 1024;
            while (cap < need)
                cap *= 2;
            char *a = realloc(x->sample, cap);
            if (a) {
                x->sample = a;
                x->cap = cap;
            }
        }
        if (need > x->cap) {
            free(x->sample);
            x->sample = NULL;
            x->tap = 0;
        } else if (len)
            memcpy(x->sample + x->bytes, data, len);
    }
    x->bytes += len;
    return len;
}
static int header(struct relay *x, const char *s) {
    struct curl_slist *list = curl_slist_append(x->headers, s);
    if (!list)
        return 0;
    x->headers = list;
    return 1;
}
void proxy_forward(Proxy *p, struct evhttp_request *r, json_t *route, const char *suffix,
                const char *method, const char *hash) {
    struct evbuffer *input = evhttp_request_get_input_buffer(r);
    size_t n = evbuffer_get_length(input);
    if (n > (size_t)p->max_body)
        return proxy_error(r, 413);
    char *body = n ? (char *)evbuffer_pullup(input, -1) : NULL, *override = NULL;
    int post = !strcmp(method, "POST") || !strcmp(method, "PATCH") || !strcmp(method, "PUT");
    if (post) {
        json_t *j = body ? json_loadb(body, n, JSON_REJECT_DUPLICATES, NULL) : NULL;
        int valid = json_is_object(j);
        json_decref(j);
        if (!valid)
            return proxy_error(r, 400);
        const char *profile = js_text(route, "profile"), *model = js_text(route, "model");
        if (*model && !strcmp(method, "POST") &&
            ((!strcmp(profile, "openai-decisions") && !strcmp(suffix, "/decisions")) ||
             (!strcmp(profile, "typesafe") && !strcmp(suffix, "/v1/systemone")))) {
            int e = proxy_model_override(model, body, n, &override);
            if (e)
                return proxy_error(r, e);
            if (override) {
                body = override;
                n = strlen(override);
            }
        }
    } else if (n)
        return proxy_error(r, 400);
    const char *key = js_text(
        p->keys,
        js_text(json_object_get(json_object_get(route, "set_headers"), "Authorization"), "secret"));
    char auth[4224], url[4096];
    if (!*key ||
        snprintf(url, sizeof url, "%s%s", js_text(route, "upstream"), suffix) >= (int)sizeof url) {
        free(override);
        return proxy_error(r, 500);
    }
    snprintf(auth, sizeof auth, "Authorization: Bearer %s", key);
    struct relay *x = calloc(1, sizeof *x);
    if (!x) {
        free(override);
        return proxy_error(r, 500);
    }
    x->p = p;
    x->r = r;
    x->override = override;
    if (!strcmp(method, "POST") && !strcmp(suffix, "/responses")) x->refusal_key = key;
    x->activity = x->start = now();
    x->tap = proxy_usage_mode(route) == 1 && strcmp(method, "HEAD") && strcmp(suffix, "/models");
    int err = admit(x, route, suffix, method, n, hash);
    if (err) {
        free(override);
        json_decref(x->meta);
        free(x);
        return proxy_error(r, err);
    }
    x->easy = curl_easy_init();
    x->deadline = evtimer_new(p->base, expired, x);
    x->retry = evtimer_new(p->base, resume, x);
    if (!x->easy || !x->deadline || !x->retry || !header(x, auth) || !header(x, "Expect:") ||
        !header(x, "Accept: application/json, text/event-stream") ||
        (post && !header(x, "Content-Type: application/json")))
        return finish(x, 0);
#define SET(k, v)                                                                                  \
    if (curl_easy_setopt(x->easy, CURLOPT_##k, v) != CURLE_OK)                                     \
    return finish(x, 0)
    SET(URL, url);
    SET(PROXY, "");
    SET(FOLLOWLOCATION, 0L);
    SET(PROTOCOLS_STR, "http,https");
    SET(NOSIGNAL, 1L);
    SET(CONNECTTIMEOUT, 15L);
    SET(MAXAGE_CONN, 90L);
    SET(HTTPHEADER, x->headers);
    SET(WRITEFUNCTION, receive);
    SET(WRITEDATA, x);
    SET(PRIVATE, x);
    if (post) {
        SET(POSTFIELDSIZE, (long)n);
        SET(COPYPOSTFIELDS, body);
    }
    if (!strcmp(method, "HEAD")) {
        SET(NOBODY, 1L);
    } else if (strcmp(method, "POST") && strcmp(method, "GET")) {
        SET(CUSTOMREQUEST, method);
    }
#undef SET
    if (!submit(x, 0))
        return respond(x, 0, 503);
    evhttp_connection_set_closecb(evhttp_request_get_connection(r), disconnected, x);
}

// Shared accounting functions, native transport bridge.
#include "internal/app/proxy/listener/store.inc"
