#include "internal/app/serve/jobs/runner/result.h"
#include "internal/app/serve/jobs/runner/events.h"
#include <limits.h>

/* Progress is recorded as it happens. Only count completed, consecutively
 * numbered turns and never turn absent usage into a measured total. During
 * recovery these are the only observations that survived the child. */
static int collect_usage(sqlite3 *db, json_t *run) {
    sqlite3_stmt *stmt = NULL;
    int rc =
        sqlite3_prepare_v2(db,
                           "SELECT event_type, data FROM main.job_run_events_v2 "
                           "WHERE run_id=? AND event_type IN ('turn_complete','phase') ORDER BY id",
                           -1, &stmt, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 1, js_text(run, "id"), -1, SQLITE_STATIC);
    if (rc != SQLITE_OK) {
        sqlite3_finalize(stmt);
        return -1;
    }
    json_int_t turns = 0, started = 0, input = 0, output = 0;
    int measured = 1, ordered = 1;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *kind = (const char *)sqlite3_column_text(stmt, 0);
        const char *raw = (const char *)sqlite3_column_text(stmt, 1);
        json_t *data = raw ? json_loads(raw, JSON_REJECT_DUPLICATES, NULL) : NULL;
        if (kind && !strcmp(kind, "phase")) {
            if (!strcmp(js_text(data, "text"), "provider_request"))
                started++;
        } else {
            json_t *seq = json_object_get(data, "turn");
            if (!json_is_integer(seq) || json_integer_value(seq) != turns + 1)
                ordered = 0;
            turns++;
            json_t *in = json_object_get(data, "input_tokens"),
                   *out = json_object_get(data, "output_tokens");
            json_int_t i = json_integer_value(in), o = json_integer_value(out);
            if (!json_is_integer(in) || !json_is_integer(out) || i < 0 || o < 0 ||
                i > LLONG_MAX - input || o > LLONG_MAX - output)
                measured = 0;
            else {
                input += i;
                output += o;
            }
        }
        json_decref(data);
    }
    int end = sqlite3_finalize(stmt);
    if (rc != SQLITE_DONE || end != SQLITE_OK)
        return -1;
    /* A pre-existing Go run may already have persisted metrics. */
    if (!turns || !ordered)
        return 0;
    if (json_object_set_new(run, "turn_count", json_integer(turns)))
        return -1;
    if (!measured || (started && started != turns))
        return 0; /* v2 stores unset counters as zero, as in Go. */
    if (json_object_set_new(run, "input_tokens", json_integer(input)) ||
        json_object_set_new(run, "output_tokens", json_integer(output)))
        return -1;
    return 0;
}

/* Re-check the durable marker under the caller's transaction; neither a
 * stale copy of a run nor a late child receipt can overwrite a terminal row. */
static int live_status(sqlite3 *db, json_t *run, char status[24]) {
    if (!json_is_object(run) || !*js_text(run, "id"))
        return -1;
    sqlite3_stmt *stmt = NULL;
    int rc =
        sqlite3_prepare_v2(db, "SELECT status FROM main.job_runs_v2 WHERE id=?", -1, &stmt, NULL);
    if (rc == SQLITE_OK)
        rc = sqlite3_bind_text(stmt, 1, js_text(run, "id"), -1, SQLITE_STATIC);
    if (rc == SQLITE_OK)
        rc = sqlite3_step(stmt);
    const char *s = rc == SQLITE_ROW ? (const char *)sqlite3_column_text(stmt, 0) : NULL;
    int found = s && strlen(s) < 24;
    if (found)
        strcpy(status, s);
    return sqlite3_finalize(stmt) == SQLITE_OK && found ? 0 : -1;
}

static int finish_receipt(sqlite3 *db, json_t *run, const char *status, const char *reason,
                          const char *error) {
    char stamp[32];
    js_now(time(NULL), stamp);
    json_t *fields = json_pack("{s:s,s:s,s:s,s:s}", "status", status, "exit_reason", reason,
                               "finished_at", stamp, "updated_at", stamp);
    if (!fields)
        return -1;
    int rc = json_object_update(run, fields);
    json_decref(fields);
    if (!error)
        json_object_del(run, "error");
    /* The storage view materializes its zero defaults. Do not copy those
     * into event data as if they were observed usage. collect_usage restores
     * measured counters (including a reported zero) where available. */
    static const char *const counts[] = {"turn_count", "input_tokens", "output_tokens"};
    for (size_t i = 0; i < sizeof counts / sizeof counts[0]; ++i)
        if (!json_integer_value(json_object_get(run, counts[i])))
            json_object_del(run, counts[i]);
    if (rc || (error && json_object_set_new(run, "error", js_output(error))) ||
        collect_usage(db, run) || js_put(db, "runs", run, 0))
        return -1;

    /* Use Go's terminal event shape, without copying response or tool contents. */
    json_t *data = json_object();
    if (!data)
        return -1;
    static const char *const keys[] = {"status",     "attempt",      "exit_code",
                                       "error",      "exit_reason",  "truncated",
                                       "turn_count", "input_tokens", "output_tokens"};
    for (size_t i = 0; i < sizeof keys / sizeof keys[0]; ++i) {
        json_t *v = json_object_get(run, keys[i]);
        if (v && json_object_set(data, keys[i], v)) {
            json_decref(data);
            return -1;
        }
    }
    rc = js_event_data(db, js_text(run, "id"), status, "run finished", data);
    json_decref(data);
    return rc;
}

static const char *job_error(int code, const char *fallback) {
    /* Actor exit status is the error channel. Never include raw stderr in a
     * receipt; the fallback is a fixed scheduler diagnostic. */
    switch (code) {
    case 67:
        return "named job configuration is invalid or unavailable";
    case 68:
        return "installed job profile, route or policy denied";
    case 69:
        return "job workspace unavailable";
    case 70:
        return "job provider reply failed or was invalid";
    case 71:
        return "job workspace read failed or was not permitted";
    case 72:
        return "could not publish job progress";
    case 73:
        return "job provider refused the request";
    case 74:
        return "job provider refused the request (refusal handover failed)";
    default:
        return fallback && *fallback && strlen(fallback) <= 128 ? fallback : "job runner failed";
    }
}

int js_finish_llm(sqlite3 *db, json_t *run, const char *status, int code, const char *out,
                  const char *err, int truncated) {
    char previous[24];
    if (!status || live_status(db, run, previous))
        return -1;
    if (!strcmp(previous, "cancel_requested"))
        status = "cancelled";
    else if (strcmp(previous, "running"))
        return -1;
    const char *reason, *error = NULL;
    if (!strcmp(status, "cancelled")) {
        reason = "cancelled";
        error = "context canceled";
        code = -1;
    } else if (!strcmp(status, "timed_out")) {
        reason = "timeout";
        error = "context deadline exceeded";
        code = -1;
    } else if (!strcmp(status, "succeeded") || !strcmp(status, "failed")) {
        /* Stdout is reserved for a successful final response. Don't promote
         * incomplete bytes from a dead, failed or cancelled worker. */
        const char *text = out ? out : "";
        int empty = !text[strspn(text, " \t\n\r\v\f")];
        if (!strcmp(status, "succeeded") && !code && !empty && !truncated) {
            json_t *response = json_string(text);
            if (!response) {
                status = "failed";
                reason = "exception";
                error = "job returned an invalid response";
            } else {
                reason = "natural_completion";
                if (json_object_set_new(run, "response", response))
                    return -1;
            }
        } else {
            status = "failed";
            reason = "exception";
            if (truncated) {
                error = "job output exceeded capture limit";
            } else if (code == 65) {
                reason = "max_turns_exceeded";
                error = "max turns exceeded";
                truncated = 1;
            } else if (code == 66 || (!code && empty)) {
                reason = "empty_response";
                error = "empty job response";
            } else {
                error = job_error(code, err);
            }
        }
    } else {
        return -1;
    }
    if (json_object_set_new(run, "exit_code", json_integer(code)) ||
        json_object_set_new(run, "truncated", json_boolean(!!truncated)))
        return -1;
    return finish_receipt(db, run, status, reason, error);
}

int js_interrupt(sqlite3 *db, json_t *run) {
    char previous[24];
    if (live_status(db, run, previous))
        return -1;
    json_t *job = js_one(db, "SELECT doc FROM jobs WHERE id=?", js_text(run, "job_id"));
    int legacy = job && (strcmp(js_text(job, "runner_type"), "llm") ||
                         !json_object_get(json_object_get(job, "runner_config"), "agent_name"));
    json_decref(job);
    if (legacy) {
        // Preserve the pre-existing program/text recovery contract.
        const char *status = !strcmp(previous, "cancel_requested") ? "cancelled" : "failed";
        char stamp[32];
        js_now(time(NULL), stamp);
        return json_object_set_new(run, "status", json_string(status)) ||
               json_object_set_new(run, "finished_at", json_string(stamp)) ||
               json_object_set_new(run, "error", json_string("interrupted")) ||
               js_put(db, "runs", run, 0) || js_event(db, js_text(run, "id"), "finished", "interrupted");
    }
    if (!strcmp(previous, "cancel_requested"))
        return finish_receipt(db, run, "cancelled", "cancelled", "context canceled");
    if (strcmp(previous, "running") && strcmp(previous, "claimed"))
        return -1;
    /* We cannot infer an exit code or replay an already claimed execution. */
    return finish_receipt(db, run, "failed", "worker_lost", "interrupted");
}
