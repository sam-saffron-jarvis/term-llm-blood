#include "internal/app/proxy/shard/shard.h"
#include "internal/sqliteutil/store.h"
#include <string.h>

int proxy_shard_clone(Proxy *dst, Proxy *src) {
    json_t *cfg = json_deep_copy(src->cfg);
    if (!cfg)
        return 0;

    json_t *keys = json_deep_copy(src->keys);
    if (!keys) {
        json_decref(cfg);
        return 0;
    }

    sqlite3 *db = proxy_writer_open(src->db);
    if (!db || db_current_routes(db, cfg)) {
        if (db)
            sqlite3_close(db);
        json_decref(keys);
        json_decref(cfg);
        return 0;
    }

    dst->cfg = cfg;
    dst->keys = keys;
    dst->db = db;
    dst->rev = src->rev;
    memcpy(dst->admin, src->admin, sizeof dst->admin);
    dst->limit = src->limit;
    dst->timeout_ms = src->timeout_ms;
    dst->days = src->days;
    dst->max_body = src->max_body;
    return 1;
}
