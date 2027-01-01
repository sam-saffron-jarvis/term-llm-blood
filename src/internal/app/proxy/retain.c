#include "internal/app/proxy/relay.h"
#include <limits.h>

int proxy_retain(sqlite3 *db, long long now_ms, int days) {
    const long long day_ms = 86400000LL;
    if (!db || days <= 0 || days > LLONG_MAX / day_ms)
        return -1;
    long long age_ms = days * day_ms;
    if (now_ms < LLONG_MIN + age_ms)
        return 0;

    // One atomic statement, using the v17 (started, seq) index for oldest-first batches.
    static const char sql[] =
        "DELETE FROM main.requests WHERE seq IN ("
        "SELECT seq FROM main.requests WHERE started < ?1 "
        "AND outcome NOT IN "
        "('','unknown','active','in_progress','in-progress','started','running','pending') "
        "AND CASE WHEN json_valid(data) THEN json_extract(data,'$.ended') IS NOT 0 ELSE 1 END "
        "ORDER BY started,seq LIMIT 500)";
    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_int64(stmt, 1, now_ms - age_ms);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    int deleted = rc == SQLITE_DONE ? sqlite3_changes(db) : -1;
    return sqlite3_finalize(stmt) == SQLITE_OK ? deleted : -1;
}
