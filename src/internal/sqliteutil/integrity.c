#include "internal/sqliteutil/store.h"

int db_integrity(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    int ok = 0;

    if (sqlite3_prepare_v2(db, "PRAGMA main.integrity_check", -1, &stmt, NULL) != SQLITE_OK)
        return -1;
    if (sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_TEXT) {
        const unsigned char *result = sqlite3_column_text(stmt, 0);
        if (result && sqlite3_column_bytes(stmt, 0) == 2 && memcmp(result, "ok", 2) == 0)
            ok = sqlite3_step(stmt) == SQLITE_DONE;
    }
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok)
        return -1;

    if (sqlite3_prepare_v2(db, "PRAGMA main.foreign_key_check", -1, &stmt, NULL) != SQLITE_OK)
        return -1;
    ok = sqlite3_step(stmt) == SQLITE_DONE;
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok)
        return -1;

    return 0;
}
