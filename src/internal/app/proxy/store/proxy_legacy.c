#include "internal/sqliteutil/store.h"

static const char *old_text(sqlite3_stmt *stmt, int col) {
    if (sqlite3_column_type(stmt, col) != SQLITE_TEXT)
        return NULL;
    const char *text = (const char *)sqlite3_column_text(stmt, col);
    if (!text || !*text || strlen(text) != (size_t)sqlite3_column_bytes(stmt, col))
        return NULL;
    return text;
}

static int old_grants(sqlite3 *db, const char *id, const char *raw, int current) {
    json_t *routes = json_loads(raw, JSON_REJECT_DUPLICATES, NULL);
    int result = -1;
    if (json_is_array(routes)) {
        size_t i;
        json_t *route;
        json_array_foreach(routes, i, route) {
            const char *name = json_string_value(route);
            if (!name || !*name || strlen(name) != json_string_length(route))
                goto done;
        }
        // Do not resolve stale route names against today's route authorities.
        result = current ? db_grant_insert(db, id, routes) : 0;
    }
done:
    json_decref(routes);
    return result;
}

int db_proxy_old(sqlite3 *db, int64_t rev) {
    sqlite3_stmt *src = NULL, *dst = NULL;
    int rc, result = -1;
    if (!db || rev <= 0 || db_table(db, "old_callers") != 1 || db_table(db, "callers") != 1 ||
        db_table(db, "grants") != 1)
        return -1;
    if (sqlite3_prepare_v2(
            db, "SELECT id,name,digest,rev,grants,created,revoked FROM main.old_callers ORDER BY rowid",
            -1, &src, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(
            db, "INSERT INTO main.callers(id,name,hash,created,revoked) VALUES(?1,?2,?3,?4,?5)", -1,
            &dst, NULL) != SQLITE_OK)
        goto done;

    while ((rc = sqlite3_step(src)) == SQLITE_ROW) {
        const char *id = old_text(src, 0), *name = old_text(src, 1);
        const char *digest = old_text(src, 2), *raw = old_text(src, 4);
        if (!id || !name || !digest || strspn(digest, "0123456789abcdef") != 64 || digest[64] || !raw ||
            sqlite3_column_type(src, 3) != SQLITE_INTEGER ||
            sqlite3_column_type(src, 5) != SQLITE_INTEGER ||
            sqlite3_column_type(src, 6) != SQLITE_INTEGER)
            goto done;
        int64_t old_rev = sqlite3_column_int64(src, 3);
        int64_t created = sqlite3_column_int64(src, 5);
        if (old_rev <= 0 || old_rev > rev || created < 0 || created > INT64_MAX / 1000)
            goto done;
        int current = old_rev == rev;
        int revoked = !current || sqlite3_column_int64(src, 6) != 0;
        if (sqlite3_bind_text(dst, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
            sqlite3_bind_text(dst, 2, name, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
            sqlite3_bind_text(dst, 3, digest, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
            sqlite3_bind_int64(dst, 4, created * 1000) != SQLITE_OK ||
            sqlite3_bind_int(dst, 5, revoked) != SQLITE_OK || sqlite3_step(dst) != SQLITE_DONE ||
            sqlite3_changes(db) != 1 || sqlite3_reset(dst) != SQLITE_OK ||
            old_grants(db, id, raw, current) != 0)
            goto done;
    }
    if (rc == SQLITE_DONE)
        result = 0;
done:
    if (sqlite3_finalize(dst) != SQLITE_OK)
        result = -1;
    if (sqlite3_finalize(src) != SQLITE_OK)
        result = -1;
    return result;
}
