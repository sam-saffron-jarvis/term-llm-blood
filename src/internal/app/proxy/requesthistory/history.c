#include "internal/app/proxy/requesthistory/record.h"

static int history_before(json_t *value, sqlite3_int64 *before) {
    const char *s = json_string_value(value);
    if (!s)
        return 0;
    sqlite3_int64 n = 0;
    for (size_t i = 0; i < json_string_length(value); i++) {
        int digit = (unsigned char)s[i] - '0';
        if (digit < 0 || digit > 9 || n > (INT64_MAX - digit) / 10)
            return 0;
        n = n * 10 + digit;
    }
    *before = n;
    return n > 0;
}

json_t *pr_history(sqlite3 *db, json_t *filters, int limit) {
    static const struct {
        const char *key, *clause;
    } fields[] = {
        {"since", " AND started>=CAST(? AS INTEGER)"},
        {"until", " AND started<=CAST(? AS INTEGER)"},
        {"id", " AND id=?"},
        {"caller", " AND caller=?"},
        {"route", " AND route=?"},
        {"method", " AND method=?"},
        {"outcome", " AND outcome=?"},
        {"path", " AND (instr(CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END,?)>0"
                 " OR instr(COALESCE(CASE WHEN json_valid(data) THEN "
                 "json_extract(data,'$.local_prefix') END,'')"
                 "||ltrim(path,'/'),?)>0)"},
    };
    if (!db || !json_is_object(filters) || limit <= 0)
        return NULL;

    char sql[1024] = "SELECT seq,data FROM requests WHERE 1=1";
    json_t *cursor = json_object_get(filters, "before");
    sqlite3_int64 before = 0;
    if (cursor) {
        if (!history_before(cursor, &before))
            return NULL;
        strcat(sql, " AND seq < ?");
    }

    json_t *args[sizeof(fields) / sizeof(fields[0]) + 1];
    int count = 0;
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); i++) {
        json_t *value = json_object_get(filters, fields[i].key);
        if (!value)
            continue;
        if (!json_is_string(value))
            return NULL;
        if (!json_string_length(value))
            continue;
        strcat(sql, fields[i].clause);
        args[count++] = value;
        if (!strcmp(fields[i].key, "path"))
            args[count++] = value;
    }
    strcat(sql, " ORDER BY seq DESC LIMIT ?");

    sqlite3_stmt *stmt = NULL;
    json_t *rows = NULL, *result = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        goto done;
    int bind = 1;
    if (cursor && sqlite3_bind_int64(stmt, bind++, before) != SQLITE_OK)
        goto done;
    for (int i = 0; i < count; i++) {
        if (sqlite3_bind_text64(stmt, bind++, json_string_value(args[i]),
                                json_string_length(args[i]), SQLITE_STATIC,
                                SQLITE_UTF8) != SQLITE_OK)
            goto done;
    }
    if (sqlite3_bind_int64(stmt, bind, (sqlite3_int64)limit + 1) != SQLITE_OK)
        goto done;

    rows = json_array();
    if (!rows)
        goto done;
    sqlite3_int64 last = 0, next = 0;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (json_array_size(rows) == (size_t)limit) {
            next = last;
            break;
        }
        last = sqlite3_column_int64(stmt, 0);
        const char *raw = (const char *)sqlite3_column_text(stmt, 1);
        if (!raw)
            goto done;
        json_t *data = json_loadb(raw, (size_t)sqlite3_column_bytes(stmt, 1), 0, NULL);
        if (!json_is_object(data)) {
            json_decref(data);
            goto done;
        }
        json_t *view = pr_view(data, last);
        json_decref(data);
        if (!view || json_array_append_new(rows, view) != 0)
            goto done;
    }
    if (rc == SQLITE_DONE || rc == SQLITE_ROW)
        result = json_pack("{s:O,s:I}", "requests", rows, "next", (json_int_t)next);

done:
    sqlite3_finalize(stmt);
    json_decref(rows);
    return result;
}
