#include "internal/app/serve/jobs/jobs.h"

static int query_span(json_t *q, const char *key, const char **text, size_t *len) {
    static const char spaces[] = " \t\r\n\v\f";
    json_t *value = json_object_get(q, key);
    *text = "";
    *len = 0;
    if (!value)
        return 0;
    if (!json_is_string(value))
        return -1;
    const char *s = json_string_value(value);
    size_t n = json_string_length(value);
    if (memchr(s, '\0', n))
        return -1;
    size_t start = strspn(s, spaces);
    while (n > start && strchr(spaces, s[n - 1]))
        n--;
    *text = s + start;
    *len = n - start;
    return 0;
}

static int page_value(json_t *q, const char *key, sqlite3_int64 fallback, sqlite3_int64 *out) {
    const char *s;
    size_t len;
    if (query_span(q, key, &s, &len) != 0)
        return -1;
    if (!len) {
        *out = fallback;
        return 0;
    }
    size_t i = s[0] == '+' ? 1 : 0;
    if (i == len)
        return -1;
    sqlite3_int64 value = 0;
    for (; i < len; i++) {
        int digit = s[i] - '0';
        if (digit < 0 || digit > 9 || value > (INT64_MAX - digit) / 10)
            return -1;
        value = value * 10 + digit;
    }
    *out = value;
    return 0;
}

static int bind_filter(sqlite3_stmt *stmt, const char *filter, size_t len) {
    if (!filter)
        return SQLITE_OK;
    return sqlite3_bind_text64(stmt, 1, filter, len, SQLITE_STATIC, SQLITE_UTF8);
}

json_t *js_list(sqlite3 *db, const char *action, const char *id, json_t *q) {
    sqlite3_int64 limit, offset;
    if (!action || page_value(q, "limit", 50, &limit) != 0 || page_value(q, "offset", 0, &offset) != 0)
        return NULL;

    const char *count_sql, *page_sql, *filter = NULL;
    size_t filter_len = 0;
    int summary = 0, events = 0;
    if (strcmp(action, "list") == 0) {
        count_sql = "SELECT count(*) FROM jobs";
        page_sql = "SELECT doc FROM jobs ORDER BY rowid DESC LIMIT ?1 OFFSET ?2";
    } else if (strcmp(action, "runs") == 0) {
        const char *job, *flag;
        size_t len;
        if (query_span(q, "job_id", &job, &filter_len) != 0 ||
            query_span(q, "summary", &flag, &len) != 0)
            return NULL;
        summary = len == 4 && memcmp(flag, "true", 4) == 0;
        if (filter_len) {
            filter = job;
            count_sql = "SELECT count(*) FROM runs WHERE job = ?1";
            page_sql = "SELECT doc FROM runs WHERE job = ?1 ORDER BY rowid DESC LIMIT ?2 OFFSET ?3";
        } else {
            count_sql = "SELECT count(*) FROM runs";
            page_sql = "SELECT doc FROM runs ORDER BY rowid DESC LIMIT ?1 OFFSET ?2";
        }
    } else if (strcmp(action, "run-events") == 0) {
        if (!id || !*id)
            return NULL;
        events = 1;
        filter = id;
        filter_len = strlen(id);
        count_sql = "SELECT count(*) FROM events WHERE run = ?1";
        page_sql = "SELECT doc, n FROM events WHERE run = ?1 ORDER BY n ASC LIMIT ?2 OFFSET ?3";
    } else {
        return NULL;
    }

    sqlite3_stmt *stmt = NULL;
    json_t *data = NULL, *result = NULL;
    if (sqlite3_prepare_v2(db, count_sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_filter(stmt, filter, filter_len) != SQLITE_OK || sqlite3_step(stmt) != SQLITE_ROW)
        goto done;
    sqlite3_int64 total = sqlite3_column_int64(stmt, 0);
    sqlite3_finalize(stmt);
    stmt = NULL;

    int param = filter ? 2 : 1;
    if (sqlite3_prepare_v2(db, page_sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_filter(stmt, filter, filter_len) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, param, limit) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, param + 1, offset) != SQLITE_OK)
        goto done;
    data = json_array();
    if (!data)
        goto done;

    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const unsigned char *raw = sqlite3_column_text(stmt, 0);
        if (!raw)
            goto done;
        json_t *doc = json_loadb((const char *)raw, sqlite3_column_bytes(stmt, 0), 0, NULL);
        if (!json_is_object(doc)) {
            json_decref(doc);
            goto done;
        }
        if (summary) {
            json_t *reduced = js_summary(doc);
            json_decref(doc);
            doc = reduced;
            if (!doc)
                goto done;
        }
        if (events && json_object_set_new(doc, "id", json_integer(sqlite3_column_int64(stmt, 1))) != 0) {
            json_decref(doc);
            goto done;
        }
        if (json_array_append_new(data, doc) != 0)
            goto done;
    }
    if (rc == SQLITE_DONE)
        result = json_pack("{s:s,s:O,s:I,s:I,s:I}", "object", "list", "data", data, "limit",
                           (json_int_t)limit, "offset", (json_int_t)offset, "total", (json_int_t)total);

done:
    sqlite3_finalize(stmt);
    json_decref(data);
    return result;
}
