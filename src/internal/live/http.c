#include "internal/live/voice.h"
#include <event2/buffer.h>
#include <pthread.h>
#include <stdatomic.h>
extern json_t *lv_cfg;
static unsigned starting;
struct setup {
    struct evhttp_request *r;
    json_t *offer, *answer;
    int code;
    atomic_int done;
    struct event *timer;
};
static void send_result(struct evhttp_request *r, int code, json_t *obj) {
    char *s = obj ? json_dumps(obj, JSON_COMPACT) : NULL;
    struct evbuffer *b = evbuffer_new();
    if (!b) {
        free(s);
        evhttp_send_error(r, 500, NULL);
        return;
    }
    evbuffer_add_printf(b, "%s", s ? s : "{\"error\":{\"message\":\"Live call unavailable\"}}");
    evhttp_add_header(evhttp_request_get_output_headers(r), "Content-Type", "application/json");
    if (obj && *js_text(obj, "session_id"))
        evhttp_add_header(evhttp_request_get_output_headers(r), "x-session-id",
                          js_text(obj, "session_id"));
    evhttp_send_reply(r, code, NULL, b);
    evbuffer_free(b);
    free(s);
}
static void gone(struct evhttp_connection *c, void *p) {
    (void)c;
    ((struct setup *)p)->r = NULL;
}
static void *start(void *p) {
    struct setup *w = p;
    w->answer = lv_start(lv_cfg, w->offer, &w->code);
    atomic_store(&w->done, 1);
    return NULL;
}
static void complete(evutil_socket_t fd, short events, void *p) {
    (void)fd;
    (void)events;
    struct setup *w = p;
    if (!atomic_load(&w->done))
        return;
    if (w->r) {
        evhttp_connection_set_closecb(evhttp_request_get_connection(w->r), NULL, NULL);
        send_result(w->r, w->code, w->answer);
    } else if (w->answer)
        lv_release(js_text(w->answer, "live_id"));
    starting--;
    event_free(w->timer);
    json_decref(w->answer);
    json_decref(w->offer);
    free(w);
}
void lv_http(struct evhttp_request *r, const char *path, int cmd) {
    const char *root = "/v1/live/sessions";
    if (!lv_cfg || strncmp(path, root, strlen(root)))
        return send_result(r, 404, NULL);
    const char *tail = path + strlen(root);
    if (*tail) {
        if (cmd != EVHTTP_REQ_DELETE || *tail != '/' || !lv_release(tail + 1))
            return send_result(r, 404, NULL);
        json_t *reply = json_pack("{s:s,s:s}", "status", "ended", "live_id", tail + 1);
        send_result(r, 200, reply);
        json_decref(reply);
        return;
    }
    if (cmd != EVHTTP_REQ_POST)
        return send_result(r, 405, NULL);
    if (starting >= 8)
        return send_result(r, 503, NULL);
    const char *ct = evhttp_find_header(evhttp_request_get_input_headers(r), "Content-Type");
    if (!ct || strncasecmp(ct, "application/json", 16) || (ct[16] && ct[16] != ';'))
        return send_result(r, 415, NULL);
    struct evbuffer *b = evhttp_request_get_input_buffer(r);
    size_t n = evbuffer_get_length(b);
    json_t *body =
        n ? json_loadb((char *)evbuffer_pullup(b, -1), n, JSON_REJECT_DUPLICATES, NULL) : NULL;
    json_t *offer = body ? lv_offer(body) : NULL;
    json_decref(body);
    if (!offer)
        return send_result(r, 400, NULL);
    struct setup *w = calloc(1, sizeof(*w));
    if (!w) {
        json_decref(offer);
        return send_result(r, 500, NULL);
    }
    w->r = r;
    w->offer = offer;
    atomic_init(&w->done, 0);
    w->timer = event_new(evhttp_connection_get_base(evhttp_request_get_connection(r)), -1,
                         EV_PERSIST, complete, w);
    struct timeval tv = {0, 10000};
    pthread_t id;
    if (!w->timer || event_add(w->timer, &tv) || pthread_create(&id, NULL, start, w)) {
        if (w->timer)
            event_free(w->timer);
        free(w);
        json_decref(offer);
        return send_result(r, 503, NULL);
    }
    starting++;
    pthread_detach(id);
    evhttp_connection_set_closecb(evhttp_request_get_connection(r), gone, w);
}
