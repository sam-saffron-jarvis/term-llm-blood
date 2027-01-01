#pragma once
#include "internal/app/proxy/proxy.h"
#include <ctype.h>
#include <limits.h>
json_t *pr_filters(const char *query);
json_t *pr_view(json_t *data, long long seq);
json_t *pr_history(sqlite3 *db, json_t *filters, int limit);
json_t *pr_usage(json_t *body);
json_t *pr_sse(const char *data, size_t len);
json_t *pr_decode(const char *data, size_t len, int sse);
int pr_attach(sqlite3 *db, const char *id, json_t *usage, long long first);
int pr_active(const char *id, int change);
int pr_wait(struct evhttp_request *r);
