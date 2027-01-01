#pragma once
#include "js.h"
#include <event2/event.h>
#include <event2/http.h>
int px_keys(json_t *, const char *);
int px_name(const char *);
int px_path(const char *);
int px_prefix(const char *);
int px_rule(const char *);
int px_url(const char *, int);
int px_headers(json_t *, json_t *);
int px_route(json_t *, json_t *);
int px_config(json_t *);
const char *px_match(json_t *, const char *, const char *);
json_t *px_grants(json_t *, json_t *);
int px_has(json_t *, const char *);
json_t *px_discovery(json_t *, json_t *, int64_t);
json_t *px_callers(sqlite3 *, int64_t);
json_t *px_lookup(sqlite3 *, const char *, int64_t);
int px_health(int);
typedef struct {
    sqlite3 *db;
    json_t *cfg, *keys;
    int64_t rev;
    char admin[65];
    struct event_base *base;
    struct evhttp *http;
    struct evhttp_bound_socket *listener;
    int limit, timeout_ms, days, active, draining;
    int64_t max_body;
    sqlite3_stmt *begin, *end, *identity, *money;
    struct engine *engine;
    struct ProxyWriterBox *box;
    int shard, stopfd;
    unsigned long long served;
} Proxy;
int px_init(Proxy *, json_t *);
int px_digest(const char *, char[65]);
json_t *px_issue(Proxy *, json_t *, int *);
int px_revoke(Proxy *, const char *);
void px_forward(Proxy *, struct evhttp_request *, json_t *, const char *, const char *,
                const char *);
void px_error(struct evhttp_request *, int);
