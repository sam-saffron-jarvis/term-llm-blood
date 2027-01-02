#pragma once
#include "internal/app/serve/jobs/jobs.h"
#include <event2/event.h>
#include <event2/http.h>
int proxy_keys(json_t *, const char *);
int proxy_name(const char *);
int proxy_path(const char *);
int proxy_prefix(const char *);
int proxy_rule(const char *);
int proxy_valid_url(const char *, int);
int proxy_headers(json_t *, json_t *);
int proxy_match_route(json_t *, json_t *);
int proxy_config(json_t *);
const char *proxy_match(json_t *, const char *, const char *);
json_t *proxy_grants(json_t *, json_t *);
int proxy_has(json_t *, const char *);
#define PROXY_CAPABILITIES "X-Term-LLM-Proxy-Capabilities"
enum { PROXY_CAP_ON_REFUSAL = 1, PROXY_CAP_STALL_GUARD = 2 };
unsigned proxy_discovery_caps(const char *, size_t);
json_t *proxy_discovery(json_t *, json_t *, int64_t, unsigned);
json_t *proxy_project_refusal(json_t *, json_t *);
int proxy_health(int);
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
int proxy_init(Proxy *, json_t *);
int proxy_digest(const char *, char[65]);
json_t *proxy_issue(Proxy *, json_t *, int *);
int proxy_revoke(Proxy *, const char *);
void proxy_forward(Proxy *, struct evhttp_request *, json_t *, const char *, const char *,
                const char *);
void proxy_error(struct evhttp_request *, int);
