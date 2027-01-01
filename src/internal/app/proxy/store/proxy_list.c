#include "internal/sqliteutil/store.h"

json_t *db_callers(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    // Only expose route names with an exact match in the current authority snapshot.
    const char *sql = "SELECT c.id,c.name,c.created,c.revoked!=0,"
                      " (SELECT json_group_array(g.route ORDER BY g.route COLLATE BINARY)"
                      "  FROM main.grants AS g JOIN temp.current_routes AS r"
                      "    ON g.route COLLATE BINARY=r.name AND g.authority COLLATE BINARY=r.authority"
                      "  WHERE g.caller=c.id AND c.revoked=0)"
                      " FROM main.callers AS c ORDER BY c.rowid";
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return NULL;

    json_t *callers = json_array();
    if (!callers)
        goto fail;

    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *raw = (const char *)sqlite3_column_text(stmt, 4);
        json_t *grants = raw ? json_loadb(raw, sqlite3_column_bytes(stmt, 4), 0, NULL) : NULL;
        if (!json_is_array(grants)) {
            json_decref(grants);
            goto fail;
        }
        json_t *caller =
            json_pack("{s:s,s:s,s:I,s:b,s:O}", "id", (const char *)sqlite3_column_text(stmt, 0), "name",
                      (const char *)sqlite3_column_text(stmt, 1), "created",
                      (json_int_t)sqlite3_column_int64(stmt, 2), "revoked", sqlite3_column_int(stmt, 3),
                      "grants", grants);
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
