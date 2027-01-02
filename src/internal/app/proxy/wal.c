#include "internal/app/proxy/relay.h"

static int pragma_is_int(sqlite3 *db, const char *sql, int expected) {
    sqlite3_stmt *stmt = NULL;
    int ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
             sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_INTEGER &&
             sqlite3_column_int64(stmt, 0) == expected && sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static int enable_wal(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    const unsigned char *mode;
    int ok = sqlite3_prepare_v2(db, "PRAGMA main.journal_mode=WAL", -1, &stmt, NULL) == SQLITE_OK &&
             sqlite3_step(stmt) == SQLITE_ROW && (mode = sqlite3_column_text(stmt, 0)) != NULL &&
             sqlite3_stricmp((const char *)mode, "wal") == 0 && sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

int proxy_wal(sqlite3 *db) {
    /* The caller owns isolation and schema validation; run after v17 initialization. */
    if (!db || sqlite3_db_readonly(db, "main") != 0 || !sqlite3_get_autocommit(db) ||
        sqlite3_busy_timeout(db, 3000) != SQLITE_OK ||
        !pragma_is_int(db, "PRAGMA main.user_version", 17) || !enable_wal(db) ||
        sqlite3_exec(db, "PRAGMA main.synchronous=NORMAL", NULL, NULL, NULL) != SQLITE_OK ||
        !pragma_is_int(db, "PRAGMA main.synchronous", 1))
        return 0;

    /* Match Go's default passive auto-checkpoints; do not force a startup checkpoint. */
    int persist_wal = 0;
    sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist_wal);
    return sqlite3_wal_autocheckpoint(db, 1000) == SQLITE_OK;
}
