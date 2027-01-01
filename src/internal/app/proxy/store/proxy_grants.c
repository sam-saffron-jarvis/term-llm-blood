#include "internal/sqliteutil/store.h"

int db_grant_insert(sqlite3 *db, const char *id, json_t *routes) {
    sqlite3_stmt *stmt = NULL;
    size_t i;
    json_t *route;
    int result = -1;

    if (!json_is_array(routes))
        return -1;
    if (json_array_size(routes) == 0)
        return 0;
    if (sqlite3_prepare_v2(db,
                           "INSERT INTO main.grants(caller,route,authority) "
                           "SELECT ?1,name,authority FROM temp.current_routes WHERE name=?2",
                           -1, &stmt, NULL) != SQLITE_OK)
        goto done;
    if (sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK)
        goto done;

    json_array_foreach(routes, i, route) {
        if (!json_is_string(route) ||
            sqlite3_bind_text64(stmt, 2, json_string_value(route), json_string_length(route),
                                SQLITE_STATIC, SQLITE_UTF8) != SQLITE_OK ||
            sqlite3_step(stmt) != SQLITE_DONE || sqlite3_changes(db) != 1 ||
            sqlite3_reset(stmt) != SQLITE_OK)
            goto done;
    }
    result = 0;

done:
    if (sqlite3_finalize(stmt) != SQLITE_OK)
        return -1;
    return result;
}
