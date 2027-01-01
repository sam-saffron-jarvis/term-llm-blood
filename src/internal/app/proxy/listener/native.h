#pragma once
#include "internal/sqliteutil/store.h"
#include "internal/app/proxy/shard/shard.h"
json_t *proxy_admin(Proxy *, const char *, const char *, json_t *, int *);
json_t *proxy_admin_history(Proxy *, const char *, int *);
json_t *proxy_update_grants(Proxy *, json_t *, int *);
json_t *proxy_explicit_grants(json_t *, json_t *);
