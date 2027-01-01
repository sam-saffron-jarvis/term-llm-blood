#define _GNU_SOURCE
#include "internal/tools/jobtools/queued_job_wait.h"
#include "internal/tools/jobtools/queued_job_enqueue.h"

/* Must fit the private RPC and the parent provider's JSON history budget.
 * A single full job response fits even if every byte needs JSON escaping. */
#define WAIT_WIRE_LIMIT 410000u
#define WAIT_COUNT_LIMIT 8u
#define WAIT_ID_LIMIT 128u

static int native_id(const char *id, const char *prefix) {
    return strlen(id) == 28 && !strncmp(id, prefix, 4) && strspn(id + 4, "0123456789abcdef") == 24;
}

/* Unlike foreground cancellation, these states describe the durable worker. */
static int phase(const char *status) {
    if (!strcmp(status, "queued") || !strcmp(status, "claimed") || !strcmp(status, "running") ||
        !strcmp(status, "cancel_requested"))
        return 1;
    if (!strcmp(status, "succeeded") || !strcmp(status, "failed") || !strcmp(status, "cancelled") ||
        !strcmp(status, "timed_out") || !strcmp(status, "skipped"))
        return 0;
    return -1;
}

static int native_stamp(const char *value, time_t *stamp) {
    struct tm tm = {0};
    if (strlen(value) != 20)
        return 0;
    char *end = strptime(value, "%Y-%m-%dT%H:%M:%SZ", &tm);
    if (!end || *end)
        return 0;
    *stamp = timegm(&tm);
    return 1;
}

static json_t *project(json_t *run) {
    const char *state = js_text(run, "status");
    int pending = phase(state);
    json_t *out = json_pack("{s:s,s:s,s:s}", "job_id", js_text(run, "job_id"), "run_id",
                            js_text(run, "id"), "status", state);
    if (!out || pending < 0)
        goto error;
    const char *started = js_text(run, "started_at"), *finished = js_text(run, "finished_at");
    if (*started && json_object_set_new(out, "started_at", json_string(started)))
        goto error;
    if (pending)
        return out;
    if (*finished && json_object_set_new(out, "finished_at", json_string(finished)))
        goto error;
    time_t from, to;
    if (native_stamp(started, &from) && native_stamp(finished, &to) &&
        json_object_set_new(out, "duration_seconds", json_real(difftime(to, from))))
        goto error;
    static const char *const fields[] = {"error",      "exit_reason",  "exit_code",    "truncated",
                                         "turn_count", "input_tokens", "output_tokens"};
    for (size_t i = 0; i < sizeof fields / sizeof fields[0]; i++) {
        json_t *v = json_object_get(run, fields[i]);
        /* Native usage columns default to zero even if unmeasured. Match
         * Go's omitted counters, but keep a recorded exit code of zero. */
        if (i >= 4 && !json_integer_value(v))
            continue;
        if (v && !json_is_null(v) && !json_is_false(v) &&
            (!json_is_string(v) || json_string_length(v)) && json_object_set(out, fields[i], v))
            goto error;
    }
    /* No partial output, reasoning, logs, or worker stderr. The job writes a
     * response only for successful named runs after the output-cap checks. */
    if (!strcmp(state, "succeeded")) {
        json_t *response = json_object_get(run, "response");
        if (!json_is_string(response) || !json_string_length(response) ||
            json_string_length(response) > 65536 || json_object_set(out, "response", response))
            goto error;
    }
    return out;
error:
    json_decref(out);
    return NULL;
}

json_t *wait_for_jobs_snapshot(sqlite3 *db, json_t *req, int *code) {
    *code = 400;
    const char *session = js_text(req, "owner_session"), *agent = js_text(req, "owner_agent");
    json_t *runs = json_object_get(req, "run_ids"), *jobs = json_object_get(req, "job_ids");
    if (!*session || !*agent || !json_is_array(runs) || !json_is_array(jobs))
        return NULL;
    size_t nr = json_array_size(runs), nj = json_array_size(jobs);
    if (nr > WAIT_COUNT_LIMIT || nj > WAIT_COUNT_LIMIT || nr + nj > WAIT_COUNT_LIMIT || !(nr + nj))
        return NULL;
    for (size_t i = 0; i < nr + nj; i++) {
        json_t *v = i < nr ? json_array_get(runs, i) : json_array_get(jobs, i - nr);
        const char *id = json_string_value(v);
        if (!id || json_string_length(v) > WAIT_ID_LIMIT || strlen(id) != json_string_length(v))
            return NULL;
    }

    *code = 500;
    json_t *results = json_array();
    if (!results)
        return NULL;
    int pending = 0, missing = 0;
    for (size_t i = 0; i < nr + nj; i++) {
        int by_run = i < nr;
        const char *id =
            json_string_value(by_run ? json_array_get(runs, i) : json_array_get(jobs, i - nr));
        int lookup_error = 0;
        json_t *run = native_id(id, by_run ? "run_" : "job_")
                          ? queued_job_owned_run(db, session, agent, id, &lookup_error)
                          : NULL;
        if (lookup_error) {
            json_decref(run);
            goto error;
        }
        json_t *result;
        if (!run) {
            missing = 1;
            result =
                json_pack("{s:s,s:s,s:s,s:s}", "job_id", by_run ? "" : id, "run_id",
                          by_run ? id : "", "status", "not_found", "error", "job or run not found");
        } else {
            /* Fail closed if the store cannot return the exact scoped row. */
            if (strcmp(js_text(run, by_run ? "id" : "job_id"), id) ||
                !native_id(js_text(run, "id"), "run_") ||
                !native_id(js_text(run, "job_id"), "job_")) {
                json_decref(run);
                goto error;
            }
            int state = phase(js_text(run, "status"));
            pending |= state == 1;
            result = project(run);
            json_decref(run);
        }
        if (!result || json_array_append_new(results, result))
            goto error;
    }
    json_t *reply =
        json_pack("{s:o,s:b,s:b}", "results", results, "pending", pending, "missing", missing);
    char *encoded = reply ? json_dumps(reply, JSON_COMPACT) : NULL;
    if (!encoded) {
        json_decref(reply);
        return NULL;
    }
    size_t size = strlen(encoded);
    free(encoded);
    if (size > WAIT_WIRE_LIMIT) {
        json_decref(reply);
        *code = 200;
        return json_pack("{s:b}", "oversize", 1);
    }
    *code = 200;
    return reply;
error:
    json_decref(results);
    return NULL;
}
