#pragma once
#include "internal/app/proxy/ledger/writer.h"
int proxy_shard_listener(int);
int proxy_shard_count(void);
int proxy_shard_clone(Proxy *, Proxy *);
void proxy_shard_report(Proxy *, int);
uint64_t term_proxy_shards_halt(void);
