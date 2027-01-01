#define _POSIX_C_SOURCE 200809L
#include "internal/sqliteutil/store.h"

static int bind_job_text(sqlite3_stmt *stmt, int col, json_t *doc, const char *key,
                         const char *fallback) {
    json_t *value = json_object_get(doc, key);
    if (json_is_string(value))
        return sqlite3_bind_text64(stmt, col, json_string_value(value), json_string_length(value),
                                   SQLITE_TRANSIENT, SQLITE_UTF8);
    if (fallback)
        return sqlite3_bind_text(stmt, col, fallback, -1, SQLITE_STATIC);
    return sqlite3_bind_null(stmt, col);
}

static int bind_job_raw(sqlite3_stmt *stmt, int col, json_t *doc, const char *key, sqlite3_stmt *prior,
                        int old_col, const char *fallback) {
    json_t *value = json_object_get(doc, key);
    if (!value)
        return fallback ? sqlite3_bind_text(stmt, col, fallback, -1, SQLITE_STATIC)
                        : sqlite3_bind_null(stmt, col);

    // A job read through the view has already been decoded. Keep Go's original
    // JSON text if the value did not change, including its escapes and whitespace.
    if (prior && sqlite3_column_type(prior, old_col) == SQLITE_TEXT) {
        const char *old = (const char *)sqlite3_column_text(prior, old_col);
        if (!old)
            return SQLITE_NOMEM;
        json_t *parsed = json_loadb(old, sqlite3_column_bytes(prior, old_col),
                                    JSON_DECODE_ANY | JSON_ALLOW_NUL, NULL);
        int same = parsed && json_equal(value, parsed);
        json_decref(parsed);
        if (same)
            return sqlite3_bind_value(stmt, col, sqlite3_column_value(prior, old_col));
    }

    // An explicit JSON null is raw JSON text; an absent value is SQL NULL.
    char *encoded = json_dumps(value, JSON_COMPACT | JSON_ENCODE_ANY);
    if (!encoded)
        return SQLITE_NOMEM;
    int rc = sqlite3_bind_text(stmt, col, encoded, -1, SQLITE_TRANSIENT);
    free(encoded);
    return rc;
}

static int bind_job_int(sqlite3_stmt *stmt, int col, json_t *doc, const char *key,
                        sqlite3_int64 fallback) {
    json_t *value = json_object_get(doc, key);
    return sqlite3_bind_int64(stmt, col, json_is_integer(value) ? json_integer_value(value) : fallback);
}

static int bind_job_due(sqlite3_stmt *stmt, int col, time_t due) {
    if (!due)
        return sqlite3_bind_null(stmt, col);
    struct tm utc;
    if (!gmtime_r(&due, &utc) || utc.tm_year < -1900 || utc.tm_year > 8099)
        return SQLITE_RANGE;
    char stamp[32];
    int n = snprintf(stamp, sizeof stamp, "%04d-%02d-%02dT%02d:%02d:%02dZ", utc.tm_year + 1900,
                     utc.tm_mon + 1, utc.tm_mday, utc.tm_hour, utc.tm_min, utc.tm_sec);
    return n == 20 ? sqlite3_bind_text(stmt, col, stamp, n, SQLITE_TRANSIENT) : SQLITE_RANGE;
}

int db_put_job(sqlite3 *db, json_t *doc, time_t due) {
    static const char sql[] =
        "INSERT INTO main.jobs_v2 (id,name,enabled,runner_type,runner_config,trigger_type,"
        "trigger_config,schedule_timezone,concurrency_policy,max_concurrent_runs,retry_policy,"
        "timeout_seconds,misfire_policy,labels,next_run_at,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " name=excluded.name,enabled=excluded.enabled,runner_type=excluded.runner_type,"
        " runner_config=excluded.runner_config,trigger_type=excluded.trigger_type,"
        " trigger_config=excluded.trigger_config,schedule_timezone=excluded.schedule_timezone,"
        " concurrency_policy=excluded.concurrency_policy,max_concurrent_runs=excluded.max_concurrent_"
        "runs,"
        " retry_policy=excluded.retry_policy,timeout_seconds=excluded.timeout_seconds,"
        " misfire_policy=excluded.misfire_policy,labels=excluded.labels,"
        " next_run_at=excluded.next_run_at,updated_at=excluded.updated_at";
    sqlite3_stmt *stmt = NULL, *prior = NULL;
    int rc = -1;
    if (!*js_text(doc, "id") ||
        sqlite3_prepare_v2(db,
                           "SELECT runner_config,trigger_config,retry_policy,labels "
                           "FROM main.jobs_v2 WHERE id=?",
                           -1, &prior, NULL) != SQLITE_OK ||
        bind_job_text(prior, 1, doc, "id", NULL) != SQLITE_OK)
        goto done;
    int found = sqlite3_step(prior);
    if (found != SQLITE_ROW && found != SQLITE_DONE)
        goto done;
    sqlite3_stmt *old = found == SQLITE_ROW ? prior : NULL;
    json_t *enabled = json_object_get(doc, "enabled");
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_job_text(stmt, 1, doc, "id", NULL) != SQLITE_OK ||
        bind_job_text(stmt, 2, doc, "name", NULL) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 3, !enabled || json_is_true(enabled)) != SQLITE_OK ||
        bind_job_text(stmt, 4, doc, "runner_type", NULL) != SQLITE_OK ||
        bind_job_raw(stmt, 5, doc, "runner_config", old, 0, "{}") != SQLITE_OK ||
        bind_job_text(stmt, 6, doc, "trigger_type", NULL) != SQLITE_OK ||
        bind_job_raw(stmt, 7, doc, "trigger_config", old, 1, "{}") != SQLITE_OK ||
        bind_job_text(stmt, 8, doc, "schedule_timezone", NULL) != SQLITE_OK ||
        bind_job_text(stmt, 9, doc, "concurrency_policy", "forbid") != SQLITE_OK ||
        bind_job_int(stmt, 10, doc, "max_concurrent_runs", 1) != SQLITE_OK ||
        bind_job_raw(stmt, 11, doc, "retry_policy", old, 2, NULL) != SQLITE_OK ||
        bind_job_int(stmt, 12, doc, "timeout_seconds", 300) != SQLITE_OK ||
        bind_job_text(stmt, 13, doc, "misfire_policy", "skip") != SQLITE_OK ||
        bind_job_raw(stmt, 14, doc, "labels", old, 3, NULL) != SQLITE_OK ||
        bind_job_due(stmt, 15, due) != SQLITE_OK ||
        bind_job_text(stmt, 16, doc, "created_at", NULL) != SQLITE_OK ||
        bind_job_text(stmt, 17, doc, "updated_at", NULL) != SQLITE_OK)
        goto done;
    sqlite3_finalize(prior);
    prior = NULL;
    rc = sqlite3_step(stmt) == SQLITE_DONE ? 0 : -1;
done:
    sqlite3_finalize(prior);
    sqlite3_finalize(stmt);
    return rc;
}
