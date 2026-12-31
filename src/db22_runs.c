#include "db22.h"

int d22_runs_view(sqlite3 *db) {
    return d22_exec(db, "CREATE TEMP VIEW IF NOT EXISTS runs(rowid,id,job,doc,status) AS "
                        "SELECT rowid, id, job_id, json_patch('{}', json_object("
                        "'id', id, 'job_id', job_id, 'attempt', attempt, 'trigger', trigger, "
                        "'scheduled_for', d22_time(scheduled_for), 'status', status, "
                        "'worker_id', worker_id, 'session_id', session_id, "
                        "'started_at', d22_time(started_at), 'finished_at', d22_time(finished_at), "
                        "'exit_code', exit_code, 'error', error, 'stdout', stdout, 'stderr', stderr, "
                        "'thinking', thinking, 'response', response, 'exit_reason', exit_reason, "
                        "'truncated', json(CASE WHEN truncated THEN 'true' ELSE 'false' END), "
                        "'turn_count', turn_count, 'input_tokens', input_tokens, "
                        "'output_tokens', output_tokens, 'created_at', d22_time(created_at), "
                        "'updated_at', d22_time(updated_at))), status FROM main.job_runs_v2");
}
