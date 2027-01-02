#include "internal/sqliteutil/store.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int sql_hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int sql_bind_param(sqlite3_stmt *q, int idx, json_t *v) {
    if (!v || json_is_null(v))
        return sqlite3_bind_null(q, idx);
    if (json_is_boolean(v))
        return sqlite3_bind_int(q, idx, json_is_true(v) ? 1 : 0);
    if (json_is_integer(v))
        return sqlite3_bind_int64(q, idx, (sqlite3_int64)json_integer_value(v));
    if (json_is_real(v))
        return sqlite3_bind_double(q, idx, json_real_value(v));
    if (json_is_string(v))
        return sqlite3_bind_text(q, idx, json_string_value(v), (int)json_string_length(v),
                                 SQLITE_TRANSIENT);
    if (json_is_object(v)) {
        json_t *hx = json_object_get(v, "hex");
        if (json_is_string(hx)) {
            const char *s = json_string_value(hx);
            size_t n = json_string_length(hx);
            if (n % 2 != 0)
                return SQLITE_ERROR;
            unsigned char *buf = n ? malloc(n / 2) : NULL;
            if (n && !buf)
                return SQLITE_NOMEM;
            for (size_t i = 0; i < n; i += 2) {
                int hi = sql_hex_nibble(s[i]), lo = sql_hex_nibble(s[i + 1]);
                if (hi < 0 || lo < 0) {
                    free(buf);
                    return SQLITE_ERROR;
                }
                buf[i / 2] = (unsigned char)((hi << 4) | lo);
            }
            int rc = sqlite3_bind_blob(q, idx, buf ? (const void *)buf : (const void *)"",
                                       (int)(n / 2), SQLITE_TRANSIENT);
            free(buf);
            return rc;
        }
    }
    return SQLITE_ERROR;
}

static json_t *sql_col_value(sqlite3_stmt *q, int i) {
    switch (sqlite3_column_type(q, i)) {
    case SQLITE_NULL: return json_null();
    case SQLITE_INTEGER: return json_integer(sqlite3_column_int64(q, i));
    case SQLITE_FLOAT: return json_real(sqlite3_column_double(q, i));
    case SQLITE_TEXT: {
        const char *s = (const char *)sqlite3_column_text(q, i);
        int n = sqlite3_column_bytes(q, i);
        return s ? json_stringn(s, (size_t)n) : json_string("");
    }
    case SQLITE_BLOB: {
        const unsigned char *b = (const unsigned char *)sqlite3_column_blob(q, i);
        int n = sqlite3_column_bytes(q, i);
        static const char hex[] = "0123456789abcdef";
        char *s = malloc((size_t)n * 2 + 1);
        if (!s)
            return NULL;
        for (int j = 0; j < n; j++) {
            s[j * 2] = hex[b[j] >> 4];
            s[j * 2 + 1] = hex[b[j] & 15];
        }
        s[n * 2] = '\0';
        json_t *obj = json_pack("{s:s#}", "hex", s, (size_t)n * 2);
        free(s);
        return obj;
    }
    }
    return json_null();
}

json_t *db_sql_batch(sqlite3 *db, json_t *stmts, char *errbuf, size_t errcap) {
    if (!db || !json_is_array(stmts))
        return NULL;
    json_t *results = json_array();
    if (!results)
        return NULL;
    size_t i;
    json_t *stmt;
    json_array_foreach(stmts, i, stmt) {
        json_t *sql_val = json_is_object(stmt) ? json_object_get(stmt, "sql") : NULL;
        const char *sql = json_is_string(sql_val) ? json_string_value(sql_val) : "";
        json_t *params = json_is_object(stmt) ? json_object_get(stmt, "params") : NULL;
        sqlite3_stmt *q = NULL;
        if (!*sql || sqlite3_prepare_v2(db, sql, -1, &q, NULL) != SQLITE_OK || !q) {
            if (errbuf && errcap)
                snprintf(errbuf, errcap, "%s", sqlite3_errmsg(db));
            json_decref(results);
            return NULL;
        }
        int expected = sqlite3_bind_parameter_count(q);
        int given = json_is_array(params) ? (int)json_array_size(params) : 0;
        if (expected != given) {
            sqlite3_finalize(q);
            if (errbuf && errcap)
                snprintf(errbuf, errcap, "bind count mismatch");
            json_decref(results);
            return NULL;
        }
        for (int p = 0; p < given; p++) {
            if (sql_bind_param(q, p + 1, json_array_get(params, (size_t)p)) != SQLITE_OK) {
                if (errbuf && errcap)
                    snprintf(errbuf, errcap, "%s", sqlite3_errmsg(db));
                sqlite3_finalize(q);
                json_decref(results);
                return NULL;
            }
        }
        json_t *rows = json_array();
        int rc, failed = !rows;
        while (!failed && (rc = sqlite3_step(q)) == SQLITE_ROW) {
            json_t *row = json_object();
            if (!row) {
                failed = 1;
                break;
            }
            for (int c = 0; c < sqlite3_column_count(q); c++) {
                json_t *val = sql_col_value(q, c);
                if (!val || json_object_set_new(row, sqlite3_column_name(q, c), val)) {
                    json_decref(val);
                    failed = 1;
                    break;
                }
            }
            if (failed || json_array_append_new(rows, row)) {
                json_decref(row);
                failed = 1;
                break;
            }
        }
        if (!failed && rc != SQLITE_DONE) {
            if (errbuf && errcap)
                snprintf(errbuf, errcap, "%s", sqlite3_errmsg(db));
            failed = 1;
        }
        sqlite3_finalize(q);
        if (failed) {
            json_decref(rows);
            json_decref(results);
            return NULL;
        }
        json_t *entry = json_pack("{s:O,s:i,s:I}", "rows", rows, "changes", sqlite3_changes(db),
                                  "last_id", (json_int_t)sqlite3_last_insert_rowid(db));
        json_decref(rows);
        if (!entry || json_array_append_new(results, entry)) {
            json_decref(entry);
            json_decref(results);
            return NULL;
        }
    }
    return results;
}

int db_events_view(sqlite3 *db) {
    // Keep n as the canonical insertion-order ID; js_list adds it to the response.
    // json_set preserves explicit JSON null, unlike json_patch.
    return db_exec(
        db, "CREATE TEMP VIEW events(n,run,doc) AS "
            "SELECT id,run_id,CASE WHEN json_valid(data) THEN json_set(doc,'$.data',json(data)) "
            "ELSE doc END FROM ("
            "SELECT id,run_id,data,json_patch("
            "json_object('run_id',run_id,'event_type',event_type,'created_at',db_timestamp(created_at)),"
            "CASE WHEN message IS NULL OR message='' THEN '{}' "
            "ELSE json_object('message',message) END) AS doc FROM main.job_run_events_v2);"
            // Trigger target names must be unqualified in SQLite. The canonical table assigns the ID.
            "CREATE TEMP TRIGGER db_events_insert INSTEAD OF INSERT ON temp.events BEGIN "
            "INSERT INTO job_run_events_v2(run_id,event_type,message,data,created_at) "
            "VALUES(NEW.run,json_extract(NEW.doc,'$.event_type'),"
            "json_extract(NEW.doc,'$.message'),NEW.doc -> '$.data',"
            "json_extract(NEW.doc,'$.created_at')); END;");
}
