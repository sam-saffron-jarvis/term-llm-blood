#include "internal/sqliteutil/store.h"

/* Reject fields that have no lossless destination rather than dropping them. */
enum field_type { TEXT, INTEGER, BOOLEAN, VALUE, STAMP };
struct field {
    const char *name;
    enum field_type type;
};

static const struct field job_fields[] = {
    {"id", TEXT},
    {"name", TEXT},
    {"enabled", BOOLEAN},
    {"runner_type", TEXT},
    {"runner_config", VALUE},
    {"trigger_type", TEXT},
    {"trigger_config", VALUE},
    {"schedule_timezone", TEXT},
    {"concurrency_policy", TEXT},
    {"max_concurrent_runs", INTEGER},
    {"retry_policy", VALUE},
    {"timeout_seconds", INTEGER},
    {"misfire_policy", TEXT},
    {"labels", VALUE},
    {"next_run_at", STAMP},
    {"created_at", STAMP},
    {"updated_at", STAMP},
};
static const struct field run_fields[] = {
    {"id", TEXT},
    {"job_id", TEXT},
    {"attempt", INTEGER},
    {"trigger", TEXT},
    {"scheduled_for", STAMP},
    {"status", TEXT},
    {"worker_id", TEXT},
    {"session_id", TEXT},
    {"started_at", STAMP},
    {"finished_at", STAMP},
    {"exit_code", INTEGER},
    {"error", TEXT},
    {"stdout", TEXT},
    {"stderr", TEXT},
    {"thinking", TEXT},
    {"response", TEXT},
    {"exit_reason", TEXT},
    {"truncated", BOOLEAN},
    {"turn_count", INTEGER},
    {"input_tokens", INTEGER},
    {"output_tokens", INTEGER},
    {"created_at", STAMP},
    {"updated_at", STAMP},
};
static const struct field event_fields[] = {
    {"id", INTEGER},   {"run_id", TEXT}, {"event_type", TEXT},
    {"message", TEXT}, {"data", VALUE},  {"created_at", STAMP},
};

/* The scheduler emits UTC stamps. Check the calendar as well as the syntax. */
static int valid_stamp(json_t *value) {
    const char *s = json_string_value(value);
    size_t n = json_string_length(value);
    if (!s || n < 20 || n > 30 || s[n - 1] != 'Z' || (n > 20 && (n < 22 || s[19] != '.')))
        return 0;
    for (size_t i = 0; i < n - 1; ++i) {
        char expected = i == 4 || i == 7     ? '-'
                        : i == 10            ? 'T'
                        : i == 13 || i == 16 ? ':'
                        : i == 19            ? '.'
                                             : 0;
        if (expected ? s[i] != expected : s[i] < '0' || s[i] > '9')
            return 0;
    }
    int year = atoi(s), month = atoi(s + 5), day = atoi(s + 8);
    static const int days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    return month >= 1 && month <= 12 && day >= 1 && day <= days[month - 1] + (month == 2 && leap) &&
           atoi(s + 11) < 24 && atoi(s + 14) < 60 && atoi(s + 17) < 60;
}

static int valid_doc(json_t *doc, const struct field *fields, size_t count) {
    if (!json_is_object(doc))
        return 0;
    const char *key;
    json_t *value;
    json_object_foreach(doc, key, value) {
        size_t i = 0;
        while (i < count && strcmp(key, fields[i].name))
            ++i;
        if (i == count)
            return 0;
        switch (fields[i].type) {
        case TEXT:
            if (!json_is_string(value))
                return 0;
            break;
        case INTEGER:
            if (!json_is_integer(value))
                return 0;
            break;
        case BOOLEAN:
            if (!json_is_boolean(value))
                return 0;
            break;
        case STAMP:
            if (!valid_stamp(value))
                return 0;
            break;
        case VALUE:
            break;
        }
    }
    return valid_stamp(json_object_get(doc, "created_at"));
}

static int matches(sqlite3_stmt *s, int column, json_t *value) {
    const char *text = json_string_value(value);
    size_t n = json_string_length(value);
    if (!text || sqlite3_column_type(s, column) != SQLITE_TEXT)
        return 0;
    const unsigned char *stored = sqlite3_column_text(s, column);
    return stored && n == (size_t)sqlite3_column_bytes(s, column) && !memcmp(stored, text, n);
}

static json_t *read_doc(sqlite3_stmt *s) {
    if (sqlite3_column_type(s, 1) != SQLITE_TEXT)
        return NULL;
    const char *text = (const char *)sqlite3_column_text(s, 1);
    return text ? json_loadb(text, (size_t)sqlite3_column_bytes(s, 1), JSON_REJECT_DUPLICATES, NULL)
                : NULL;
}

static int copy_documents(sqlite3 *db, int job) {
    const char *sql = job ? "SELECT id,doc,due,strftime('%Y-%m-%dT%H:%M:%SZ',due,'unixepoch') "
                            "FROM main.jobs ORDER BY rowid"
                          : "SELECT id,doc,job,status FROM main.runs ORDER BY rowid";
    const struct field *fields = job ? job_fields : run_fields;
    size_t count = job ? sizeof job_fields / sizeof *job_fields : sizeof run_fields / sizeof *run_fields;
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return -1;
    int rc;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        json_t *doc = read_doc(s);
        int result = -1;
        if (valid_doc(doc, fields, count) && *js_text(doc, "id") &&
            matches(s, 0, json_object_get(doc, "id")) &&
            valid_stamp(json_object_get(doc, "updated_at"))) {
            if (job) {
                sqlite3_int64 due = sqlite3_column_int64(s, 2);
                json_t *next = json_object_get(doc, "next_run_at");
                if (sqlite3_column_type(s, 2) == SQLITE_INTEGER && due >= 0 &&
                    (sqlite3_int64)(time_t)due == due && (due ? matches(s, 3, next) : !next) &&
                    *js_text(doc, "name") && *js_text(doc, "runner_type") &&
                    *js_text(doc, "trigger_type") && json_is_boolean(json_object_get(doc, "enabled")) &&
                    json_object_get(doc, "runner_config") && json_object_get(doc, "trigger_config"))
                    result = db_put_job(db, doc, (time_t)due);
            } else if (matches(s, 2, json_object_get(doc, "job_id")) &&
                       matches(s, 3, json_object_get(doc, "status")) && *js_text(doc, "status") &&
                       *js_text(doc, "trigger") && json_is_integer(json_object_get(doc, "attempt")) &&
                       valid_stamp(json_object_get(doc, "scheduled_for"))) {
                result = db_put_run(db, doc);
            }
        }
        json_decref(doc);
        if (result)
            break;
    }
    int finalized = sqlite3_finalize(s);
    return rc == SQLITE_DONE && finalized == SQLITE_OK ? 0 : -1;
}

static int insert_event(sqlite3_stmt *out, sqlite3_int64 id, json_t *doc) {
    json_t *value = json_object_get(doc, "data");
    char *data = value ? json_dumps(value, JSON_COMPACT | JSON_ENCODE_ANY) : NULL;
    const char *message = json_string_value(json_object_get(doc, "message"));
    int bad = (value && !data) || sqlite3_bind_int64(out, 1, id) != SQLITE_OK ||
              sqlite3_bind_text(out, 2, js_text(doc, "run_id"), -1, SQLITE_TRANSIENT) != SQLITE_OK ||
              sqlite3_bind_text(out, 3, js_text(doc, "event_type"), -1, SQLITE_TRANSIENT) != SQLITE_OK ||
              sqlite3_bind_text(out, 4, message, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
              sqlite3_bind_text(out, 5, data, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
              sqlite3_bind_text(out, 6, js_text(doc, "created_at"), -1, SQLITE_TRANSIENT) != SQLITE_OK ||
              sqlite3_step(out) != SQLITE_DONE;
    free(data);
    int reset = sqlite3_reset(out);
    return bad || reset != SQLITE_OK ? -1 : 0;
}

static int copy_events(sqlite3 *db) {
    sqlite3_stmt *in = NULL, *out = NULL;
    int rc = sqlite3_prepare_v2(db, "SELECT n,doc,run FROM main.events ORDER BY n", -1, &in, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_prepare_v2(db,
                                "INSERT INTO main.job_run_events_v2"
                                "(id,run_id,event_type,message,data,created_at) VALUES(?,?,?,?,?,?)",
                                -1, &out, NULL);
    if (rc == SQLITE_OK) {
        while ((rc = sqlite3_step(in)) == SQLITE_ROW) {
            sqlite3_int64 id = sqlite3_column_int64(in, 0);
            json_t *doc = read_doc(in);
            json_t *doc_id = json_object_get(doc, "id");
            int bad = !valid_doc(doc, event_fields, sizeof event_fields / sizeof *event_fields) ||
                      !matches(in, 2, json_object_get(doc, "run_id")) || !*js_text(doc, "event_type") ||
                      (doc_id && json_integer_value(doc_id) != id) || insert_event(out, id, doc);
            json_decref(doc);
            if (bad)
                break;
        }
    }
    int in_rc = sqlite3_finalize(in), out_rc = sqlite3_finalize(out);
    return rc == SQLITE_DONE && in_rc == SQLITE_OK && out_rc == SQLITE_OK ? 0 : -1;
}

static int require_true(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return -1;
    int ok =
        sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 1 && sqlite3_step(s) == SQLITE_DONE;
    int rc = sqlite3_finalize(s);
    return ok && rc == SQLITE_OK ? 0 : -1;
}

int db_private_jobs(sqlite3 *db) {
    static const char old_refs[] =
        "SELECT NOT EXISTS (SELECT 1 FROM main.runs r LEFT JOIN main.jobs j ON j.id=r.job "
        "WHERE j.id IS NULL) AND NOT EXISTS (SELECT 1 FROM main.events e LEFT JOIN main.runs r "
        "ON r.id=e.run WHERE r.id IS NULL) AND NOT EXISTS (SELECT 1 FROM main.sqlite_schema s, "
        "pragma_foreign_key_list(s.name,'main') f WHERE s.type='table' AND "
        "s.name NOT IN ('jobs','runs','events') AND lower(f.[table]) IN ('jobs','runs','events'))";
    static const char copied[] =
        "SELECT (SELECT count(*) FROM main.jobs)=(SELECT count(*) FROM main.jobs_v2) AND "
        "(SELECT count(*) FROM main.runs)=(SELECT count(*) FROM main.job_runs_v2) AND "
        "(SELECT count(*) FROM main.events)=(SELECT count(*) FROM main.job_run_events_v2) AND "
        "NOT EXISTS (SELECT 1 FROM main.jobs j LEFT JOIN main.jobs_v2 v ON v.id=j.id "
        "WHERE v.id IS NULL) AND NOT EXISTS (SELECT 1 FROM main.runs r LEFT JOIN main.job_runs_v2 v "
        "ON v.id=r.id AND v.job_id=r.job AND v.status=r.status WHERE v.id IS NULL) AND "
        "NOT EXISTS (SELECT 1 FROM main.events e LEFT JOIN main.job_run_events_v2 v "
        "ON v.id=e.n AND v.run_id=e.run WHERE v.id IS NULL)";
    /* Do not reuse event IDs previously allocated and then deleted, even in an empty event table. */
    static const char retire[] =
        "UPDATE main.sqlite_sequence SET seq=max(seq,coalesce((SELECT seq FROM main.sqlite_sequence "
        "WHERE name='events'),seq)) WHERE name='job_run_events_v2';"
        "INSERT INTO main.sqlite_sequence(name,seq) SELECT 'job_run_events_v2',seq "
        "FROM main.sqlite_sequence WHERE name='events' AND NOT EXISTS "
        "(SELECT 1 FROM main.sqlite_sequence WHERE name='job_run_events_v2');"
        "DROP TABLE main.events; DROP TABLE main.runs; DROP TABLE main.jobs;";
    if (require_true(db, old_refs) || db_fresh(db, "jobs") || copy_documents(db, 1) ||
        copy_documents(db, 0) || copy_events(db) || require_true(db, copied))
        return -1;
    return db_exec(db, retire);
}
