#include "internal/sqliteutil/store.h"

enum run_field_kind {
    REQUIRED_TEXT,
    OPTIONAL_TEXT,
    REQUIRED_TIME,
    OPTIONAL_TIME,
    REQUIRED_INT,
    OPTIONAL_INT,
    COUNT,
    BOOL
};

/* Use the same UTC representation as Go's time.Time SQL parameters so time
 * comparisons against those parameters work as well as driver scans. */
static int bind_run_time(sqlite3_stmt *stmt, int index, const char *text, size_t len) {
    if (len < 20 || len > 30 || text[10] != 'T' || text[len - 1] != 'Z' ||
        (len != 20 && (len == 21 || text[19] != '.')))
        return SQLITE_MISMATCH;
    for (size_t i = 0; i < len - 1; i++) {
        if (i == 4 || i == 7 || i == 13 || i == 16) {
            if (text[i] != (i < 10 ? '-' : ':'))
                return SQLITE_MISMATCH;
        } else if (i != 10 && i != 19 && (text[i] < '0' || text[i] > '9')) {
            return SQLITE_MISMATCH;
        }
    }

    char stamp[40];
    size_t end = len - 1;
    while (end > 20 && text[end - 1] == '0')
        end--;
    if (end == 20)
        end--;
    memcpy(stamp, text, end);
    stamp[10] = ' ';
    memcpy(stamp + end, " +0000 UTC", sizeof " +0000 UTC");
    return sqlite3_bind_text(stmt, index, stamp, -1, SQLITE_TRANSIENT);
}

static int bind_run_field(sqlite3_stmt *stmt, int index, json_t *value, enum run_field_kind kind) {
    if (!value || json_is_null(value)) {
        switch (kind) {
        case OPTIONAL_TEXT:
        case OPTIONAL_TIME:
        case OPTIONAL_INT:
            return sqlite3_bind_null(stmt, index);
        case COUNT:
        case BOOL:
            return sqlite3_bind_int(stmt, index, 0);
        default:
            return SQLITE_MISMATCH;
        }
    }

    switch (kind) {
    case REQUIRED_INT:
    case OPTIONAL_INT:
    case COUNT:
        return json_is_integer(value) ? sqlite3_bind_int64(stmt, index, json_integer_value(value))
                                      : SQLITE_MISMATCH;
    case BOOL:
        if (json_is_boolean(value))
            return sqlite3_bind_int(stmt, index, json_is_true(value));
        if (json_is_integer(value)) {
            json_int_t n = json_integer_value(value);
            if (n == 0 || n == 1)
                return sqlite3_bind_int(stmt, index, (int)n);
        }
        return SQLITE_MISMATCH;
    default:
        break;
    }

    const char *text = json_string_value(value);
    if (!text)
        return SQLITE_MISMATCH;
    size_t len = json_string_length(value);
    if (kind == REQUIRED_TIME || kind == OPTIONAL_TIME)
        return bind_run_time(stmt, index, text, len);
    if (kind == REQUIRED_TEXT && !len)
        return SQLITE_MISMATCH;
    return sqlite3_bind_text64(stmt, index, text, len, SQLITE_STATIC, SQLITE_UTF8);
}

int db_put_run(sqlite3 *db, json_t *doc) {
    static const struct {
        const char *key;
        enum run_field_kind kind;
    } fields[] = {
        {"id", REQUIRED_TEXT},          {"job_id", REQUIRED_TEXT},        {"attempt", REQUIRED_INT},
        {"trigger", REQUIRED_TEXT},     {"scheduled_for", REQUIRED_TIME}, {"status", REQUIRED_TEXT},
        {"worker_id", OPTIONAL_TEXT},   {"session_id", OPTIONAL_TEXT},    {"started_at", OPTIONAL_TIME},
        {"finished_at", OPTIONAL_TIME}, {"exit_code", OPTIONAL_INT},      {"error", OPTIONAL_TEXT},
        {"stdout", OPTIONAL_TEXT},      {"stderr", OPTIONAL_TEXT},        {"thinking", OPTIONAL_TEXT},
        {"response", OPTIONAL_TEXT},    {"exit_reason", OPTIONAL_TEXT},   {"truncated", BOOL},
        {"turn_count", COUNT},          {"input_tokens", COUNT},          {"output_tokens", COUNT},
        {"created_at", REQUIRED_TIME},  {"updated_at", REQUIRED_TIME},
    };
    static const char sql[] =
        "INSERT INTO main.job_runs_v2 (id, job_id, attempt, trigger, scheduled_for, status, "
        "worker_id, session_id, started_at, finished_at, exit_code, error, stdout, stderr, "
        "thinking, response, exit_reason, truncated, turn_count, input_tokens, output_tokens, "
        "created_at, updated_at) "
        "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, "
        "?17, ?18, ?19, ?20, ?21, ?22, ?23) ON CONFLICT(id) DO UPDATE SET "
        "job_id=excluded.job_id, attempt=excluded.attempt, trigger=excluded.trigger, "
        "scheduled_for=excluded.scheduled_for, status=excluded.status, worker_id=excluded.worker_id, "
        "session_id=excluded.session_id, started_at=excluded.started_at, "
        "finished_at=excluded.finished_at, "
        "exit_code=excluded.exit_code, error=excluded.error, stdout=excluded.stdout, "
        "stderr=excluded.stderr, "
        "thinking=excluded.thinking, response=excluded.response, exit_reason=excluded.exit_reason, "
        "truncated=excluded.truncated, turn_count=excluded.turn_count, "
        "input_tokens=excluded.input_tokens, "
        "output_tokens=excluded.output_tokens, created_at=excluded.created_at, "
        "updated_at=excluded.updated_at";

    if (!json_is_object(doc))
        return -1;
    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc != SQLITE_OK)
        return -1;
    for (size_t i = 0; rc == SQLITE_OK && i < sizeof fields / sizeof fields[0]; i++)
        rc = bind_run_field(stmt, (int)i + 1, json_object_get(doc, fields[i].key), fields[i].kind);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    int final_rc = sqlite3_finalize(stmt);
    return rc == SQLITE_DONE && final_rc == SQLITE_OK ? 0 : -1;
}
