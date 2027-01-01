#include "internal/app/proxy/requesthistory/record.h"
#include <stdlib.h>

int pr_attach(sqlite3 *db, const char *id, json_t *usage, long long first) {
    if (!db || !id || (usage && !json_is_object(usage)))
        return 0;
    char *encoded = usage ? json_dumps(usage, JSON_COMPACT) : NULL;
    if (usage && !encoded)
        return 0;

    const char *sql =
        "UPDATE requests SET data=CASE "
        "WHEN ?2 IS NOT NULL AND ?3>=0 THEN json_set(data,'$.usage',json(?2),'$.first_byte_ms',?3) "
        "WHEN ?2 IS NOT NULL THEN json_set(data,'$.usage',json(?2)) "
        "WHEN ?3>=0 THEN json_set(data,'$.first_byte_ms',?3) ELSE data END "
        "WHERE id=?1 AND outcome='complete' AND json_type(data)='object'";
    sqlite3_stmt *stmt = NULL;
    int ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
             sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
             (encoded ? sqlite3_bind_text(stmt, 2, encoded, -1, SQLITE_STATIC)
                      : sqlite3_bind_null(stmt, 2)) == SQLITE_OK &&
             sqlite3_bind_int64(stmt, 3, first) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_DONE &&
             sqlite3_changes(db) == 1;
    if (sqlite3_finalize(stmt) != SQLITE_OK)
        ok = 0;
    free(encoded);
    return ok;
}
