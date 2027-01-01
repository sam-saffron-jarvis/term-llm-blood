#include "internal/sqliteutil/store.h"

int db_runs_view(sqlite3 *db) {
    return db_exec(db, "CREATE TEMP VIEW IF NOT EXISTS runs(rowid,id,job,doc,status) AS "
                        "SELECT rowid, id, job_id, json_patch('{}', json_object("
                        "'id', id, 'job_id', job_id, 'attempt', attempt, 'trigger', trigger, "
                        "'scheduled_for', db_timestamp(scheduled_for), 'status', status, "
                        "'worker_id', worker_id, 'session_id', session_id, "
                        "'started_at', db_timestamp(started_at), 'finished_at', db_timestamp(finished_at), "
                        "'exit_code', exit_code, 'error', error, 'stdout', stdout, 'stderr', stderr, "
                        "'thinking', thinking, 'response', response, 'exit_reason', exit_reason, "
                        "'truncated', json(CASE WHEN truncated THEN 'true' ELSE 'false' END), "
                        "'turn_count', turn_count, 'input_tokens', input_tokens, "
                        "'output_tokens', output_tokens, 'created_at', db_timestamp(created_at), "
                        "'updated_at', db_timestamp(updated_at))), status FROM main.job_runs_v2");
}
