// libcurl owns the upstream connection pool. libevent wakes it only for a
// ready socket, an actual curl deadline, or downstream backpressure relief.
#include "internal/app/proxy/shard/shard.h"
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <signal.h>
#include <sys/socket.h>
struct engine {
    CURLM *multi;
    struct event *timer, *sigint, *sigterm, *retention, *stop;
    Proxy *owner;
};
struct watch {
    struct event *event;
    struct engine *engine;
};
void proxy_relay_done(CURL *, CURLcode);
static void drive(struct engine *e, curl_socket_t fd, int what) {
    int active, queued;
    if (curl_multi_socket_action(e->multi, fd, what, &active) != CURLM_OK) {
        event_base_loopbreak(e->owner->base);
        return;
    }
    CURLMsg *msg;
    while ((msg = curl_multi_info_read(e->multi, &queued)))
        if (msg->msg == CURLMSG_DONE)
            proxy_relay_done(msg->easy_handle, msg->data.result);
}
static void ready(evutil_socket_t fd, short flags, void *arg) {
    struct watch *w = arg;
    int events =
        (flags & EV_READ ? CURL_CSELECT_IN : 0) | (flags & EV_WRITE ? CURL_CSELECT_OUT : 0);
    drive(w->engine, fd, events);
}
static void timer_fire(evutil_socket_t fd, short flags, void *arg) {
    (void)fd;
    (void)flags;
    drive(arg, CURL_SOCKET_TIMEOUT, 0);
}
static int on_time(CURLM *multi, long ms, void *arg) {
    (void)multi;
    struct engine *e = arg;
    if (ms < 0)
        return evtimer_del(e->timer);
    struct timeval timeout = {ms / 1000, (ms % 1000) * 1000};
    return evtimer_add(e->timer, &timeout);
}
static int on_socket(CURL *easy, curl_socket_t fd, int what, void *arg, void *opaque) {
    (void)easy;
    struct engine *e = arg;
    struct watch *w = opaque;
    if (w && w->event) {
        event_free(w->event);
        w->event = NULL;
    }
    if (what == CURL_POLL_REMOVE) {
        curl_multi_assign(e->multi, fd, NULL);
        free(w);
        return 0;
    }
    if (what == CURL_POLL_NONE)
        return 0;
    if (!w) {
        w = calloc(1, sizeof *w);
        if (!w)
            return -1;
        w->engine = e;
        if (curl_multi_assign(e->multi, fd, w) != CURLM_OK) {
            free(w);
            return -1;
        }
    }
    int events = EV_PERSIST;
    if (what & CURL_POLL_IN)
        events |= EV_READ;
    if (what & CURL_POLL_OUT)
        events |= EV_WRITE;
    w->event = event_new(e->owner->base, fd, events, ready, w);
    return w->event ? event_add(w->event, NULL) : -1;
}
int proxy_reactor_submit(Proxy *p, CURL *easy) {
    return curl_multi_add_handle(p->engine->multi, easy) == CURLM_OK;
}
void proxy_reactor_remove(Proxy *p, CURL *easy) { curl_multi_remove_handle(p->engine->multi, easy); }
static void retain(evutil_socket_t fd, short flags, void *arg) {
    (void)fd;
    (void)flags;
    Proxy *p = arg;
    sqlite3_exec(
        p->db,
        "DELETE FROM money_history WHERE request_id IN (SELECT request_id FROM money_history WHERE "
        "started<1000*unixepoch('now','-400 days') ORDER BY started LIMIT 500)",
        NULL, NULL, NULL);
    if (proxy_retain(p->db, (long long)time(NULL) * 1000, p->days) < 0)
        fputs("proxy retention failed\n", stderr);
}
void proxy_reactor_drained(Proxy *p) {
    if (!p->draining || p->active)
        return;
    struct timeval grace = {0, 100000};
    event_base_loopexit(p->base, &grace);
}
static void signal_all(evutil_socket_t fd, short flags, void *arg) {
    (void)fd;
    (void)flags;
    (void)arg;
    term_proxy_shards_halt();
}
static void shutdown_proxy(evutil_socket_t fd, short flags, void *arg) {
    proxy_writer_consume(fd);
    (void)flags;
    Proxy *p = arg;
    if (p->draining)
        return;
    p->draining = 1;
    evhttp_del_accept_socket(p->http, p->listener);
    p->listener = NULL;
    if (!p->active)
        return proxy_reactor_drained(p);
    struct timeval grace = {20, 0};
    event_base_loopexit(p->base, &grace);
}
int proxy_reactor_start(Proxy *p) {
    struct engine *e = p->engine = calloc(1, sizeof *e);
    if (!e)
        return 0;
    e->owner = p;
    if (!(e->multi = curl_multi_init()) || !(e->timer = evtimer_new(p->base, timer_fire, e)) ||
        !(e->stop = event_new(p->base, p->stopfd, EV_READ | EV_PERSIST, shutdown_proxy, p)) ||
        event_add(e->stop, NULL))
        return 0;
    if (!p->shard) {
        struct timeval period = {60, 0};
        if (!(e->sigint = evsignal_new(p->base, SIGINT, signal_all, p)) ||
            !(e->sigterm = evsignal_new(p->base, SIGTERM, signal_all, p)) ||
            !(e->retention = event_new(p->base, -1, EV_PERSIST, retain, p)) ||
            event_add(e->sigint, NULL) || event_add(e->sigterm, NULL) ||
            event_add(e->retention, &period))
            return 0;
    }
    return !curl_multi_setopt(e->multi, CURLMOPT_SOCKETDATA, e) &&
           !curl_multi_setopt(e->multi, CURLMOPT_SOCKETFUNCTION, on_socket) &&
           !curl_multi_setopt(e->multi, CURLMOPT_TIMERDATA, e) &&
           !curl_multi_setopt(e->multi, CURLMOPT_TIMERFUNCTION, on_time) &&
           !curl_multi_setopt(e->multi, CURLMOPT_MAXCONNECTS, 128L) &&
           !curl_multi_setopt(e->multi, CURLMOPT_MAX_HOST_CONNECTIONS, (long)p->limit);
}
void proxy_reactor_stop(Proxy *p) {
    struct engine *e = p->engine;
    if (!p->active) {
        curl_multi_cleanup(e->multi);
        event_free(e->timer);
        event_free(e->stop);
        if (!p->shard) {
            event_free(e->sigint);
            event_free(e->sigterm);
            event_free(e->retention);
        }
        free(e);
    }
    sqlite3_finalize(p->begin);
    sqlite3_finalize(p->end);
    sqlite3_finalize(p->identity);
    sqlite3_finalize(p->money);
    sqlite3_close(p->db);
}
