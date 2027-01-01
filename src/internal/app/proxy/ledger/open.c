#include "internal/app/proxy/ledger/writer.h"
#include "internal/app/proxy/relay.h"

sqlite3 *proxy_writer_open(sqlite3 *main_db) {
    if (!main_db)
        return NULL;
    const char *path = sqlite3_db_filename(main_db, "main");
    int foreign_keys, trusted_schema, actual;
    if (!path || !*path ||
        sqlite3_db_config(main_db, SQLITE_DBCONFIG_ENABLE_FKEY, -1, &foreign_keys) != SQLITE_OK ||
        sqlite3_db_config(main_db, SQLITE_DBCONFIG_TRUSTED_SCHEMA, -1, &trusted_schema) !=
            SQLITE_OK)
        return NULL;

    // The caller already owns the proxy's private state directory and its lock.
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(path, &db,
                        SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_PRIVATECACHE,
                        NULL) != SQLITE_OK ||
        sqlite3_db_config(db, SQLITE_DBCONFIG_ENABLE_FKEY, foreign_keys, &actual) != SQLITE_OK ||
        actual != foreign_keys ||
        sqlite3_db_config(db, SQLITE_DBCONFIG_TRUSTED_SCHEMA, trusted_schema, &actual) !=
            SQLITE_OK ||
        actual != trusted_schema || !proxy_wal(db)) {
        sqlite3_close(db);
        return NULL;
    }
    return db;
}
