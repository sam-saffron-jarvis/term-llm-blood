#include "px.h"

json_t *px_callers(sqlite3 *db, int64_t rev) {
    sqlite3_stmt *stmt = NULL;
    const char *sql = "SELECT id, name, created, revoked, rev, grants "
                      "FROM callers ORDER BY rowid";
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return NULL;

    json_t *callers = json_array();
    if (!callers)
        goto fail;

    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        int revoked = sqlite3_column_int64(stmt, 3) != 0;
        json_t *grants;
        if (revoked || sqlite3_column_int64(stmt, 4) != rev) {
            grants = json_array();
        } else {
            const char *raw = (const char *)sqlite3_column_text(stmt, 5);
            grants = raw ? json_loadb(raw, sqlite3_column_bytes(stmt, 5), 0, NULL) : NULL;
        }
        if (!json_is_array(grants)) {
            json_decref(grants);
            goto fail;
        }
        size_t i;
        json_t *grant;
        json_array_foreach(grants, i, grant) {
            if (!json_is_string(grant)) {
                json_decref(grants);
                goto fail;
            }
        }

        json_t *caller =
            json_pack("{s:s,s:s,s:I,s:b,s:O}", "id", (const char *)sqlite3_column_text(stmt, 0), "name",
                      (const char *)sqlite3_column_text(stmt, 1), "created",
                      (json_int_t)sqlite3_column_int64(stmt, 2), "revoked", revoked, "grants", grants);
        json_decref(grants);
        if (!caller || json_array_append_new(callers, caller) != 0)
            goto fail;
    }
    if (rc != SQLITE_DONE)
        goto fail;

    sqlite3_finalize(stmt);
    return callers;

fail:
    sqlite3_finalize(stmt);
    json_decref(callers);
    return NULL;
}
