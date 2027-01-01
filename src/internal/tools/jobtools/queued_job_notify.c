#include "internal/tools/jobtools/queued_job_notify.h"

static const char *column_text(sqlite3_stmt *stmt, int i) {
    const char *text = (const char *)sqlite3_column_text(stmt, i);
    return text && strlen(text) == (size_t)sqlite3_column_bytes(stmt, i) ? text : "";
}

static int native_id(const char *text, const char *prefix) {
    return !strncmp(text, prefix, 4) && strlen(text + 4) == 24 &&
           strspn(text + 4, "0123456789abcdef") == 24;
}

static json_t *notice(sqlite3_stmt *stmt) {
    const char *run = column_text(stmt, 0), *job = column_text(stmt, 1),
               *agent = column_text(stmt, 2), *status = column_text(stmt, 3),
               *reason = column_text(stmt, 4);
    sqlite3_int64 published = sqlite3_column_int64(stmt, 5), ordinal = sqlite3_column_int64(stmt, 7);
    if (!native_id(run, "run_") || !native_id(job, "job_") || !*agent || strlen(agent) > 255 ||
        sqlite3_column_type(stmt, 5) != SQLITE_INTEGER || published <= 0 || ordinal <= 0)
        return NULL;

    // Only scheduler-owned state becomes notice text. Raw output, errors,
    // task prompts and evidence remain in the exact result, not the transcript.
    const char *detail = "";
    if (!strcmp(status, "failed") && !strcmp(reason, "worker_lost"))
        detail = ": interrupted; worker completion unknown";
    char text[512];
    int n = snprintf(text, sizeof text,
                     "Queued job %s (%s) %s%s\nFull result: call wait_for_jobs with run_ids [\"%s\"].",
                     job, agent, status, detail, run);
    if (n < 0 || n >= (int)sizeof text)
        return NULL;
    return json_pack("{s:s,s:s,s:s,s:s,s:I,s:s,s:s,s:I}", "job_id", job, "run_id", run,
                     "agent", agent, "status", status, "at", (json_int_t)published, "text",
                     text, "delivery", column_text(stmt, 6), "ordinal", (json_int_t)ordinal);
}

int queued_job_notify_open(sqlite3 *db) {
    /* Publish once within the same transaction that records the terminal
     * run, including crash recovery. The private marker gives millisecond
     * ordering against Web turns (job timestamps are in whole seconds).
     * Published means available in history, never a browser read receipt. */
    return js_sql(db,
                  "CREATE TRIGGER IF NOT EXISTS main.b7b_publish AFTER UPDATE OF status ON job_runs_v2 "
                  "WHEN NEW.status IN ('succeeded','failed','cancelled','timed_out') BEGIN "
                  "UPDATE b7b_owners SET published_at=CAST(round(unixepoch('subsec')*1000) AS INTEGER) "
                  "WHERE run_id=NEW.id AND job_id=NEW.job_id AND notify_when_done=1 "
                  "AND published_at IS NULL; END;"
                  "CREATE VIEW IF NOT EXISTS main.b7b_notice_journal AS "
                  "SELECT r.id AS run_id,r.job_id,o.agent_name,r.status,r.exit_reason,"
                  "o.published_at,r.rowid AS sequence,o.owner_session,o.owner_agent,"
                  "'published' AS delivery "
                  "FROM main.b7b_owners o JOIN main.job_runs_v2 r "
                  "ON r.id=o.run_id AND r.job_id=o.job_id "
                  "WHERE o.notify_when_done=1 AND o.published_at IS NOT NULL "
                  "AND r.status IN ('succeeded','failed','cancelled','timed_out')");
}

json_t *queued_job_notices(sqlite3 *db, json_t *req, int *code) {
    const char *session = js_text(req, "owner_session"), *parent = js_text(req, "owner_agent");
    if (!*session || !*parent) {
        *code = 400;
        return NULL;
    }
    static const char sql[] =
        "SELECT run_id,job_id,agent_name,status,exit_reason,"
        "published_at,delivery,row_number() OVER (ORDER BY published_at,sequence) "
        "FROM main.b7b_notice_journal WHERE owner_session=?1 AND owner_agent=?2 "
        "ORDER BY published_at,sequence LIMIT ?3";
    sqlite3_stmt *stmt = NULL;
    json_t *rows = json_array();
    int ok = rows && sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
             sqlite3_bind_text(stmt, 1, session, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(stmt, 2, parent, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_int(stmt, 3, QUEUED_JOB_NOTICE_LIMIT + 1) == SQLITE_OK;
    int rc = SQLITE_ERROR;
    while (ok && (rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (json_array_size(rows) == QUEUED_JOB_NOTICE_LIMIT) {
            ok = 0; // An invalid journal is not an empty or silently clipped chat.
        } else {
            json_t *item = notice(stmt);
            ok = item && !json_array_append_new(rows, item);
        }
    }
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok || rc != SQLITE_DONE) {
        json_decref(rows);
        *code = 500;
        return NULL;
    }
    *code = 200;
    return rows;
}
