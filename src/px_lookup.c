#include "px.h"

json_t *px_lookup(sqlite3 *db, const char *digest, int64_t rev) {
    sqlite3_stmt *stmt = NULL;
    json_t *grants = NULL;
    if (!db || !digest || !*digest)
        return NULL;

    if (sqlite3_prepare_v2(db,
                           "SELECT grants FROM callers "
                           "WHERE digest = ?1 AND rev = ?2 AND revoked = 0",
                           -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, digest, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int64(stmt, 2, rev) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_ROW) {
        const unsigned char *text = sqlite3_column_text(stmt, 0);
        if (text)
            grants = json_loadb((const char *)text, sqlite3_column_bytes(stmt, 0), 0, NULL);
    }
    sqlite3_finalize(stmt);

    if (!json_is_array(grants)) {
        json_decref(grants);
        return NULL;
    }
    return grants;
}
