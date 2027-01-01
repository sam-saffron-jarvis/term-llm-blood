#include "internal/app/proxy/relay.h"

static int add_count(json_int_t *total, json_t *record, const char *key) {
    json_t *value = json_object_get(record, key);
    if (!json_is_integer(value))
        return 0;
    json_int_t n = json_integer_value(value);
    if ((n > 0 && *total > INT64_MAX - n) || (n < 0 && *total < INT64_MIN - n))
        return -1;
    *total += n;
    return 0;
}

static int has_usage_counts(json_t *usage) {
    /* Match the numeric fields exposed by pr_view. */
    static const char *const fields[] = {"input",  "cached_input",  "cache_write",
                                         "output", "reasoning",     "total",
                                         "turns",  "cache_write_1h"};
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
        if (json_is_integer(json_object_get(usage, fields[i])))
            return 1;
    }
    return 0;
}

json_t *proxy_usage_totals(sqlite3 *db) {
    if (!db)
        return NULL;

    sqlite3_stmt *stmt = NULL;
    json_t *result = NULL;
    json_int_t requests = 0, complete = 0, errors = 0, sent = 0, received = 0;
    json_int_t usage_records = 0, input = 0, output = 0;
    if (sqlite3_prepare_v2(db, "SELECT data FROM requests ORDER BY seq DESC LIMIT 1000", -1, &stmt,
                           NULL) != SQLITE_OK)
        goto done;

    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *raw = (const char *)sqlite3_column_text(stmt, 0);
        json_t *data = raw ? json_loadb(raw, (size_t)sqlite3_column_bytes(stmt, 0), 0, NULL) : NULL;
        if (!json_is_object(data)) {
            json_decref(data);
            goto done;
        }
        ++requests;
        const char *outcome = json_string_value(json_object_get(data, "outcome"));
        if (outcome && !strcmp(outcome, "complete"))
            ++complete;
        else if (outcome && !strcmp(outcome, "error"))
            ++errors;
        json_t *usage = json_object_get(json_object_get(data, "usage"), "usage");
        usage_records += has_usage_counts(usage);
        int overflow = add_count(&sent, data, "sent") || add_count(&received, data, "received") ||
                       add_count(&input, usage, "input") || add_count(&output, usage, "output");
        json_decref(data);
        if (overflow)
            goto done;
    }
    if (rc == SQLITE_DONE)
        result = json_pack("{s:I,s:I,s:I,s:I,s:I,s:I,s:I,s:I}", "requests", requests, "complete",
                           complete, "errors", errors, "sent", sent, "received", received,
                           "usage_records", usage_records, "input", input, "output", output);

done:
    sqlite3_finalize(stmt);
    return result;
}
