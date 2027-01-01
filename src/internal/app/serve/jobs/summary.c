#include "internal/app/serve/jobs/jobs.h"

json_t *js_summary(json_t *run) {
    /* Go RunSummaryColumns, excluding raw error text. */
    static const char *const fields[] = {
        "id",        "job_id",     "attempt",      "trigger",       "scheduled_for", "status",
        "worker_id", "session_id", "started_at",   "finished_at",   "exit_code",     "exit_reason",
        "truncated", "turn_count", "input_tokens", "output_tokens", "created_at",    "updated_at",
    };

    if (!json_is_object(run))
        return NULL;
    json_t *summary = json_object();
    if (!summary)
        return NULL;

    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); i++) {
        json_t *value = json_object_get(run, fields[i]);
        if (!value)
            continue;
        json_t *copy = json_deep_copy(value);
        if (!copy || json_object_set_new(summary, fields[i], copy) != 0) {
            json_decref(summary);
            return NULL;
        }
    }
    return summary;
}
