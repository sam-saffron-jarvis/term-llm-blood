#include "internal/sqliteutil/store.h"

json_t *db_caller_lookup(sqlite3 *db, const char *digest) {
    sqlite3_stmt *stmt = NULL;
    json_t *grants = NULL;
    if (!db || !digest || !*digest)
        return NULL;

    if (sqlite3_prepare_v2(db,
                           "SELECT json_group_array(g.route ORDER BY g.route) "
                           "FROM main.callers AS c "
                           "JOIN main.grants AS g ON g.caller = c.id "
                           "JOIN temp.current_routes AS r ON g.route = r.name "
                           "AND g.authority = r.authority "
                           "WHERE c.hash = ?1 AND c.revoked = 0 AND g.client_values = '{}' "
                           "HAVING count(*) > 0",
                           -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, digest, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_ROW) {
        const unsigned char *text = sqlite3_column_text(stmt, 0);
        if (text)
            grants = json_loadb((const char *)text, sqlite3_column_bytes(stmt, 0), 0, NULL);
    }
    if (sqlite3_finalize(stmt) != SQLITE_OK || !json_is_array(grants)) {
        json_decref(grants);
        return NULL;
    }
    return grants;
}
