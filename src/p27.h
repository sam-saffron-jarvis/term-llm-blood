#pragma once
#include "pr24.h"
#include <curl/curl.h>
#include <stdint.h>
// Single event loop. JSON inputs borrowed, outputs owned; no secret fields or raw bodies in
// metadata.
int p27_retain(sqlite3 *db, long long now_ms, int days);
json_t *p27_state(json_t *cfg);                // safe public config projection for admin
json_t *p27_gemini(json_t *body);              // usage or NULL
json_t *p27_anthropic(json_t *body);           // usage or NULL
json_t *p27_ollama(json_t *body);              // usage or NULL
json_t *p27_sse(const char *data, size_t len); // final usage, SSE including populated choices
json_t *p27_aggregate(sqlite3 *db);            // numeric totals only
const char *p27_content(const char *ct);       // constant MIME string
int p27_limits(const char *id, int change, int limit); // -1 release 0 lookup +1 acquire
int p27_profile(const char *s);                        // allow compatible bearer inference profiles
int p27_override(const char *model, const char *body, size_t n,
                 char **out);                       // 0 success; 400/500 error
int p27_method(const char *s);                      // EVHTTP_REQ_* or 0
json_t *p27_defaults(json_t *cfg, json_t *visible); // visible=discovery providers array
int p27_usage_mode(json_t *route);                  // -1 invalid,0 off,1 auto
int p27_wal(sqlite3 *db);
int p27_rule(const char *, const char *, const char *);
const char *p27_verb(int);
int p27_start(Proxy *);
void p27_stop(Proxy *);
void p27_drained(Proxy *);
int p27_submit(Proxy *, CURL *);
void p27_remove(Proxy *, CURL *);
