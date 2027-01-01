#pragma once
#include "internal/app/proxy/requesthistory/record.h"
#include <curl/curl.h>
#include <stdint.h>
// Single event loop. JSON inputs borrowed, outputs owned; no secret fields or raw bodies in
// metadata.
int proxy_retain(sqlite3 *db, long long now_ms, int days);
json_t *proxy_state(json_t *cfg);                // safe public config projection for admin
json_t *proxy_gemini_usage(json_t *body);              // usage or NULL
json_t *proxy_anthropic_usage(json_t *body);           // usage or NULL
json_t *proxy_ollama_usage(json_t *body);              // usage or NULL
json_t *proxy_stream_usage(const char *data, size_t len); // final usage, SSE including populated choices
json_t *proxy_usage_totals(sqlite3 *db);            // numeric totals only
const char *proxy_content_type(const char *ct);       // constant MIME string
int proxy_forward_limit(const char *id, int change, int limit); // -1 release 0 lookup +1 acquire
int proxy_bearer_profile(const char *s);                        // allow compatible bearer inference profiles
int proxy_model_override(const char *model, const char *body, size_t n,
                 char **out);                       // 0 success; 400/500 error
int proxy_method(const char *s);                      // EVHTTP_REQ_* or 0
json_t *proxy_defaults(json_t *cfg, json_t *visible); // visible=discovery providers array
int proxy_usage_mode(json_t *route);                  // -1 invalid,0 off,1 auto
int proxy_wal(sqlite3 *db);
int proxy_rule_matches(const char *, const char *, const char *);
const char *proxy_relay_verb(int);
int proxy_reactor_start(Proxy *);
void proxy_reactor_stop(Proxy *);
void proxy_reactor_drained(Proxy *);
int proxy_reactor_submit(Proxy *, CURL *);
void proxy_reactor_remove(Proxy *, CURL *);
