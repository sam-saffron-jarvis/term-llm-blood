#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/jobtools/queued_job_enqueue.h"
#include "internal/app/serve/jobs/runner/events.h"
#include "internal/app/serve/jobs/runner/result.h"
#include "internal/tools/jobtools/queued_job_notify.h"
#include "internal/tools/jobtools/queued_job_wait.h"
#include <limits.h>
#include <openssl/sha.h>
#include <sys/stat.h>

/* Private provenance, not a new Go runner_config or a public jobs API. The
 * native definition, run, queued event and owner receipt commit together.
 * The b7b_ names are stored in existing jobs databases; renaming them needs a
 * migration. */
static const char owner_schema[] =
    "CREATE TABLE IF NOT EXISTS main.b7b_owners ("
    "run_id TEXT NOT NULL PRIMARY KEY REFERENCES job_runs_v2(id) ON DELETE CASCADE,"
    "job_id TEXT NOT NULL UNIQUE REFERENCES jobs_v2(id) ON DELETE CASCADE,"
    "owner_session TEXT NOT NULL, owner_agent TEXT NOT NULL, consent_id TEXT NOT NULL,"
    "agent_name TEXT NOT NULL, notify_when_done INTEGER NOT NULL CHECK(notify_when_done IN (0,1)),"
    "published_at INTEGER, UNIQUE(owner_session,owner_agent,consent_id));";

static struct {
    char parent[256], file[PATH_MAX], workspace[PATH_MAX];
    struct stat config, root;
} scope;

extern const char *named_job_tools_check_launch(const char *, const char *, const char *);

static int text_field(json_t *obj, const char *key, size_t limit) {
    json_t *v = json_object_get(obj, key);
    const char *s = json_string_value(v);
    return s && *s && json_string_length(v) <= limit && strlen(s) == json_string_length(v);
}

static int same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

/* A queued run cannot silently acquire a substituted root/active config.
 * Read and route eligibility are also rechecked inside the restricted actor. */
static int live_scope(sqlite3 *db) {
    char resolved[PATH_MAX];
    struct stat root, config;
    return realpath(scope.workspace, resolved) && !strcmp(resolved, scope.workspace) &&
           !stat(resolved, &root) && S_ISDIR(root.st_mode) && same_inode(&scope.root, &root) &&
           realpath(scope.file, resolved) && !strcmp(resolved, scope.file) && !stat(resolved, &config) &&
           S_ISREG(config.st_mode) && same_inode(&scope.config, &config) &&
           scope.config.st_size == config.st_size &&
           scope.config.st_ctim.tv_sec == config.st_ctim.tv_sec &&
           scope.config.st_ctim.tv_nsec == config.st_ctim.tv_nsec &&
           !named_job_tools_check_launch(scope.workspace, scope.file, sqlite3_db_filename(db, "main"));
}

static int runner_config(json_t *opts) {
    /* Exactly the native job reader contract. No fallback to legacy ask, no
     * extra parameters or capabilities. Web bridge supplies provider/model. */
    json_t *dirs = json_object_get(opts, "read_dir");
    json_t *turns = json_object_get(opts, "max_turns");
    const char *dir = json_string_value(json_array_get(dirs, 0));
    return json_is_object(opts) && json_object_size(opts) == 9 && text_field(opts, "agent_name", 255) &&
           text_field(opts, "instructions", 32768) && text_field(opts, "cwd", PATH_MAX - 1) &&
           !strcmp(js_text(opts, "cwd"), scope.workspace) && text_field(opts, "provider", 32) &&
           !strcmp(js_text(opts, "provider"), "ollama") && text_field(opts, "model", 470) &&
           text_field(opts, "tools", 9) && !strcmp(js_text(opts, "tools"), "read_file") &&
           json_array_size(dirs) == 1 && dir &&
           strlen(dir) == json_string_length(json_array_get(dirs, 0)) && !strcmp(dir, scope.workspace) &&
           json_is_false(json_object_get(opts, "persist_session")) && json_is_integer(turns) &&
           json_integer_value(turns) >= 1 && json_integer_value(turns) <= 8;
}

static int recover_scope(sqlite3 *db) {
    if (js_sql(db, owner_schema) || queued_job_notify_open(db) || js_recover(db))
        return -1;
    /* A restart never reuses earlier consent, even if the service died before
     * claiming. No started_at, worker ID, output, or exit code is invented. */
    for (;;) {
        sqlite3_stmt *s = NULL;
        if (sqlite3_prepare_v2(db, "SELECT doc FROM runs WHERE status='queued' ORDER BY rowid LIMIT 1",
                               -1, &s, NULL) != SQLITE_OK)
            return -1;
        int rc = sqlite3_step(s);
        const char *raw = rc == SQLITE_ROW ? (const char *)sqlite3_column_text(s, 0) : NULL;
        json_t *run = raw ? json_loads(raw, JSON_REJECT_DUPLICATES, NULL) : NULL;
        int end = sqlite3_finalize(s);
        if (rc == SQLITE_DONE && end == SQLITE_OK)
            return 0;
        char now[32];
        js_now(time(NULL), now);
        json_t *data = json_pack("{s:s,s:s,s:s,s:i}", "status", "failed", "exit_reason", "worker_lost",
                                 "error", "interrupted before launch", "attempt", 1);
        int bad = end != SQLITE_OK || !json_is_object(run) || !data || json_object_update(run, data) ||
                  json_object_set_new(run, "finished_at", json_string(now)) ||
                  json_object_set_new(run, "updated_at", json_string(now)) ||
                  js_put(db, "runs", run, 0) ||
                  js_event_data(db, js_text(run, "id"), "failed", "run finished", data);
        json_decref(data);
        json_decref(run);
        if (bad)
            return -1;
    }
}

sqlite3 *queued_job_open(const char *file, const char *parent, const char *workspace) {
    if (scope.parent[0] || !file || !parent || !workspace || !*parent || strlen(parent) > 255 ||
        !realpath(file, scope.file) || stat(scope.file, &scope.config) ||
        !S_ISREG(scope.config.st_mode) || !realpath(workspace, scope.workspace) ||
        strcmp(workspace, scope.workspace) || !strcmp(workspace, "/") ||
        stat(scope.workspace, &scope.root) || !S_ISDIR(scope.root.st_mode))
        return NULL;
    /* JSON array frames each component unambiguously, independently of what
     * valid UTF-8 names and paths contain. Stable across listener restart. */
    json_t *tuple = json_pack("[s,s,s]", scope.file, parent, scope.workspace);
    char *key = tuple ? json_dumps(tuple, JSON_COMPACT) : NULL;
    json_decref(tuple);
    if (!key)
        return NULL;
    unsigned char hash[SHA256_DIGEST_LENGTH];
    int hashed = SHA256((const unsigned char *)key, strlen(key), hash) != NULL;
    free(key);
    if (!hashed)
        return NULL;
    char leaf[sizeof "web-jobs-.sqlite3" + 2 * SHA256_DIGEST_LENGTH] = "web-jobs-";
    for (size_t i = 0; i < sizeof hash; ++i)
        snprintf(leaf + sizeof "web-jobs-" - 1 + 2 * i, 3, "%02x", hash[i]);
    strcat(leaf, ".sqlite3");
    strcpy(scope.parent, parent);
    sqlite3 *db = js_open_store(leaf, recover_scope);
    if (!db)
        scope.parent[0] = 0;
    return db;
}

static int bind_text(sqlite3_stmt *s, int i, const char *v) {
    return sqlite3_bind_text(s, i, v, -1, SQLITE_STATIC);
}

static int identifier(const char *id, const char *prefix) {
    return id && strlen(id) == 28 && !strncmp(id, prefix, 4) && strspn(id + 4, "0123456789abcdef") == 24;
}

json_t *queued_job_owned_run(sqlite3 *db, const char *session, const char *agent, const char *id, int *error) {
    const char *sql = identifier(id, "run_") ? "SELECT r.doc FROM runs r JOIN main.b7b_owners o ON "
                                               "r.id=o.run_id AND r.job=o.job_id WHERE "
                                               "o.owner_session=?1 AND o.owner_agent=?2 AND o.run_id=?3"
                      : identifier(id, "job_")
                          ? "SELECT r.doc FROM runs r JOIN main.b7b_owners o ON r.id=o.run_id AND "
                            "r.job=o.job_id WHERE "
                            "o.owner_session=?1 AND o.owner_agent=?2 AND o.job_id=?3"
                          : NULL;
    *error = 0;
    if (!session || !*session || !agent || strcmp(agent, scope.parent) || !sql)
        return NULL;
    sqlite3_stmt *s = NULL;
    json_t *r = NULL;
    int rc = SQLITE_ERROR;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
        bind_text(s, 1, session) == SQLITE_OK && bind_text(s, 2, agent) == SQLITE_OK &&
        bind_text(s, 3, id) == SQLITE_OK && (rc = sqlite3_step(s)) == SQLITE_ROW) {
        const char *raw = (const char *)sqlite3_column_text(s, 0);
        r = raw ? json_loads(raw, JSON_REJECT_DUPLICATES, NULL) : NULL;
    }
    if (sqlite3_finalize(s) != SQLITE_OK || (rc != SQLITE_DONE && !json_is_object(r))) {
        *error = 1;
        json_decref(r);
        return NULL;
    }
    return r;
}

int queued_job_launch_allowed(sqlite3 *db, json_t *job, const char *cfg) {
    json_t *opts = json_object_get(job, "runner_config");
    if (!cfg || strcmp(cfg, scope.file) || !live_scope(db) || !runner_config(opts) ||
        strcmp(js_text(job, "runner_type"), "llm") || strcmp(js_text(job, "trigger_type"), "manual"))
        return 0;
    sqlite3_stmt *s = NULL;
    int ok = sqlite3_prepare_v2(db,
                                "SELECT 1 FROM main.b7b_owners o JOIN main.job_runs_v2 r ON "
                                "o.run_id=r.id AND o.job_id=r.job_id "
                                "WHERE o.job_id=?1 AND o.owner_agent=?2 AND o.agent_name=?3 AND "
                                "r.attempt=1 AND r.status='running'",
                                -1, &s, NULL) == SQLITE_OK &&
             bind_text(s, 1, js_text(job, "id")) == SQLITE_OK &&
             bind_text(s, 2, scope.parent) == SQLITE_OK &&
             bind_text(s, 3, js_text(opts, "agent_name")) == SQLITE_OK && sqlite3_step(s) == SQLITE_ROW;
    return sqlite3_finalize(s) == SQLITE_OK && ok;
}

static int bind_origin(sqlite3_stmt *s, json_t *req) {
    return bind_text(s, 1, js_text(req, "owner_session")) != SQLITE_OK ||
           bind_text(s, 2, js_text(req, "owner_agent")) != SQLITE_OK;
}

static json_t *receipt(const char *job, const char *run, const char *agent) {
    return json_pack("{s:s,s:s,s:s}", "job_id", job, "run_id", run, "agent_name", agent);
}

/* Same accepted consent recovers its receipt without triggering a new run.
 * A mismatching request cannot turn an old consent into a new authorization. */
static json_t *consent_receipt(sqlite3 *db, json_t *req, int *code) {
    sqlite3_stmt *s = NULL;
    json_t *out = NULL;
    *code = 500;
    if (sqlite3_prepare_v2(
            db,
            "SELECT o.job_id,o.run_id,o.agent_name,o.notify_when_done,j.runner_config,j.timeout_seconds "
            "FROM main.b7b_owners o JOIN main.jobs_v2 j ON j.id=o.job_id "
            "WHERE o.owner_session=?1 AND o.owner_agent=?2 AND o.consent_id=?3",
            -1, &s, NULL) != SQLITE_OK ||
        bind_origin(s, req) || bind_text(s, 3, js_text(req, "consent_id")) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(s);
    if (rc == SQLITE_DONE) {
        *code = 404;
    } else if (rc == SQLITE_ROW) {
        const char *raw = (const char *)sqlite3_column_text(s, 4);
        json_t *saved = raw ? json_loads(raw, JSON_REJECT_DUPLICATES, NULL) : NULL;
        int same =
            saved && json_equal(saved, json_object_get(req, "runner_config")) &&
            sqlite3_column_int(s, 3) == json_is_true(json_object_get(req, "notify_when_done")) &&
            sqlite3_column_int64(s, 5) ==
                json_integer_value(json_object_get(req, "timeout_seconds"));
        json_decref(saved);
        if (!same) {
            *code = 409;
            goto done;
        }
        out = receipt((const char *)sqlite3_column_text(s, 0), (const char *)sqlite3_column_text(s, 1),
                      (const char *)sqlite3_column_text(s, 2));
        if (out)
            *code = 200;
    }
done:
    if (sqlite3_finalize(s) != SQLITE_OK) {
        json_decref(out);
        *code = 500;
        return NULL;
    }
    return out;
}

static int owner_put(sqlite3 *db, json_t *req, const char *job, const char *run, const char *agent) {
    sqlite3_stmt *s = NULL;
    int ok =
        sqlite3_prepare_v2(db,
                           "INSERT INTO "
                           "main.b7b_owners(owner_session,owner_agent,consent_id,job_id,run_id,agent_"
                           "name,notify_when_done) "
                           "VALUES(?1,?2,?3,?4,?5,?6,?7)",
                           -1, &s, NULL) == SQLITE_OK &&
        !bind_origin(s, req) && bind_text(s, 3, js_text(req, "consent_id")) == SQLITE_OK &&
        bind_text(s, 4, job) == SQLITE_OK && bind_text(s, 5, run) == SQLITE_OK &&
        bind_text(s, 6, agent) == SQLITE_OK &&
        sqlite3_bind_int(s, 7, json_is_true(json_object_get(req, "notify_when_done"))) == SQLITE_OK &&
        sqlite3_step(s) == SQLITE_DONE;
    return sqlite3_finalize(s) == SQLITE_OK && ok ? 0 : -1;
}

/* Keep a finite service queue and ensure every accepted subscription remains
 * enumerable instead of dropping older terminal messages from a chat. */
static int capacity(sqlite3 *db, json_t *req) {
    sqlite3_stmt *s = NULL;
    int result = -1;
    if (sqlite3_prepare_v2(db,
                           "SELECT (SELECT count(*) FROM main.job_runs_v2 WHERE status IN "
                           "('queued','claimed','running','cancel_requested'))<64, "
                           "(SELECT count(*) FROM main.b7b_owners WHERE owner_session=?1 AND "
                           "owner_agent=?2 AND notify_when_done=1)<?3",
                           -1, &s, NULL) == SQLITE_OK &&
        !bind_origin(s, req) && sqlite3_bind_int(s, 3, QUEUED_JOB_NOTICE_LIMIT) == SQLITE_OK &&
        sqlite3_step(s) == SQLITE_ROW)
        result = sqlite3_column_int(s, 0) &&
                 (sqlite3_column_int(s, 1) || json_is_false(json_object_get(req, "notify_when_done")));
    return sqlite3_finalize(s) == SQLITE_OK ? result : -1;
}

static json_t *enqueue(sqlite3 *db, json_t *req, int *code) {
    json_t *opts = json_object_get(req, "runner_config");
    json_t *timeout = json_object_get(req, "timeout_seconds");
    json_t *out = NULL, *job = NULL, *run = NULL;
    if (json_object_size(req) != 7 || !runner_config(opts) || !json_is_integer(timeout) ||
        json_integer_value(timeout) < 1 || json_integer_value(timeout) > 3600 ||
        !json_is_boolean(json_object_get(req, "notify_when_done"))) {
        *code = 400;
        return NULL;
    }
    if (js_sql(db, "BEGIN IMMEDIATE")) {
        *code = 503;
        return NULL;
    }
    out = consent_receipt(db, req, code);
    if (out || *code != 404)
        goto done;
    if (!live_scope(db)) {
        *code = 409;
        goto done;
    }
    int cap = capacity(db, req);
    if (cap <= 0) {
        *code = cap < 0 ? 500 : 429;
        goto done;
    }
    *code = 500;
    char id[40], stamp[32];
    time_t now = time(NULL);
    js_now(now, stamp);
    if (js_id("job_", id))
        goto done;
    job = json_pack("{s:s,s:s,s:b,s:s,s:O,s:s,s:{},s:s,s:O,s:s,s:{s:s},s:s,s:s}", "id", id, "name", id,
                    "enabled", 1, "runner_type", "llm", "runner_config", opts, "trigger_type", "manual",
                    "trigger_config", "concurrency_policy", "forbid", "timeout_seconds", timeout,
                    "misfire_policy", "run", "labels", "term_llm_queue_agent", "ephemeral", "created_at",
                    stamp, "updated_at", stamp);
    if (!job || js_put(db, "jobs", job, 0) || !(run = js_queue(db, job, "manual", now)) ||
        owner_put(db, req, id, js_text(run, "id"), js_text(opts, "agent_name")))
        goto done;
    out = receipt(id, js_text(run, "id"), js_text(opts, "agent_name"));
    if (out)
        *code = 202;
done:
    json_decref(job);
    json_decref(run);
    if (!out || js_sql(db, "COMMIT")) {
        js_sql(db, "ROLLBACK");
        if (out) {
            *code = 500;
            json_decref(out);
            out = NULL;
        }
    }
    return out;
}

json_t *queued_job_dispatch(sqlite3 *db, json_t *req, int *code) {
    *code = 400;
    if (!json_is_object(req) || !text_field(req, "action", 32) ||
        !text_field(req, "owner_session", 255) || !text_field(req, "owner_agent", 255) ||
        strcmp(js_text(req, "owner_agent"), scope.parent))
        return NULL;
    const char *op = js_text(req, "action");
    if (!strcmp(op, "notices"))
        return queued_job_notices(db, req, code);
    if (!strcmp(op, "wait-snapshot"))
        return wait_for_jobs_snapshot(db, req, code);
    if (!strcmp(op, "enqueue")) {
        if (!text_field(req, "consent_id", 255))
            return NULL;
        return enqueue(db, req, code);
    }
    return NULL;
}
