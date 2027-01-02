#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/sqliteutil/store.h"
#include "internal/tools/jobtools/queued_job_enqueue.h"
#include <event2/http.h>
#include <event2/keyvalq_struct.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>

const char *js_text(json_t *obj, const char *key) {
    const char *s = json_string_value(json_object_get(obj, key));
    return s ? s : "";
}
void js_now(time_t t, char out[32]) {
    struct tm tm;
    gmtime_r(&t, &tm);
    strftime(out, 32, "%Y-%m-%dT%H:%M:%SZ", &tm);
}
int js_id(const char *prefix, char out[40]) {
    uint8_t bytes[12];
    if (strlen(prefix) > 12 || getrandom(bytes, 12, 0) != 12)
        return -1;
    strcpy(out, prefix);
    for (int i = 0; i < 12; i++)
        sprintf(out + strlen(prefix) + i * 2, "%02x", bytes[i]);
    return 0;
}
int js_sql(sqlite3 *db, const char *sql) {
    return sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK ? 0 : -1;
}
sqlite3 *js_open_store(const char *leaf, int (*recover)(sqlite3 *)) {
    if (!leaf || !*leaf || strchr(leaf, '/') || !strcmp(leaf, ".") || !strcmp(leaf, "..") || !recover)
        return NULL;
    const char *home = getenv("HOME"), *xdg = getenv("XDG_DATA_HOME");
    char dir[4000], path[4096];
    struct stat s;
    if (!home || *home != '/')
        return NULL;
    int n = xdg && *xdg == '/' ? snprintf(dir, sizeof dir, "%s/term-llm", xdg)
                               : snprintf(dir, sizeof dir, "%s/.local/share/term-llm", home);
    if (n < 1 || n >= (int)sizeof dir)
        return NULL;
    for (char *p = dir + 1; *p; p++)
        if (*p == '/') {
            *p = 0;
            mkdir(dir, 0700);
            *p = '/';
        }
    mkdir(dir, 0700);
    if (lstat(dir, &s) || !S_ISDIR(s.st_mode) || s.st_uid != geteuid() || (s.st_mode & 022))
        return NULL;
    n = snprintf(path, sizeof path, "%s/%s", dir, leaf);
    if (n < 1 || n >= (int)sizeof path)
        return NULL;
#ifdef __APPLE__
    int lease = -1;
#endif
    sqlite3 *db = NULL;
    int fd = open(path, O_CLOEXEC | O_RDWR | O_CREAT | O_NOFOLLOW, 0600);
    if (fd < 0)
        return NULL;
    if (fstat(fd, &s) || !S_ISREG(s.st_mode) || s.st_uid != geteuid() || (s.st_mode & 022) ||
        s.st_nlink != 1)
        goto fail;
    // The listener can exit just before its scheduler finishes reaping a
    // worker and commits the interrupted receipt. Allow a bounded handover,
    // never a second owner or a separate lock inode after a path replacement.
#ifdef __APPLE__
    for (int i = 0; (lease = term_mac_store_lock(path)) < 0; ++i) {
#else
    for (int i = 0; flock(fd, LOCK_EX | LOCK_NB); ++i) {
#endif
        if (errno != EWOULDBLOCK || i >= 50)
            goto fail;
        usleep(10000);
    }
    struct stat locked;
    if (lstat(path, &locked) || locked.st_dev != s.st_dev || locked.st_ino != s.st_ino ||
        locked.st_nlink != 1 || locked.st_uid != geteuid() || (locked.st_mode & 022))
        goto fail;
    if (sqlite3_open_v2(path, &db,
                        SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE |
                            SQLITE_OPEN_PRIVATECACHE,
                        NULL) != SQLITE_OK)
        goto fail;
    sqlite3_busy_timeout(db, 5000);
    sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 4194304);
    int persist_wal = 0;
    sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist_wal);
    if (js_sql(db, "PRAGMA trusted_schema=OFF;PRAGMA foreign_keys=ON;BEGIN IMMEDIATE") ||
        db_scheduler(db) || recover(db) || js_sql(db, "COMMIT") ||
        js_sql(db, "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL"))
        goto fail;
    // The private scheduler process owns fd until exit. The worker exec does
    // not inherit it, and failed open attempts never retain a lease.
    return db;
fail:
    sqlite3_close(db);
#ifdef __APPLE__
    if (lease >= 0)
        close(lease);
#endif
    close(fd);
    return NULL;
}
sqlite3 *js_open(void) {
    return js_open_store("jobs_v2.db", js_recover);
}
int js_put(sqlite3 *db, const char *table, json_t *doc, time_t due) {
    return !strcmp(table, "jobs") ? db_put_job(db, doc, due) : db_put_run(db, doc);
}
json_t *js_one(sqlite3 *db, const char *sql, const char *id) {
    sqlite3_stmt *s = NULL;
    json_t *obj = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    if (id)
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT);
    if (sqlite3_step(s) == SQLITE_ROW)
        obj = json_loads((const char *)sqlite3_column_text(s, 0), JSON_REJECT_DUPLICATES, NULL);
    sqlite3_finalize(s);
    return obj;
}
static int schedule(json_t *job, time_t now, time_t *due) {
    const char *kind = js_text(job, "trigger_type");
    json_t *cfg = json_object_get(job, "trigger_config");
    *due = 0;
    json_object_del(job, "next_run_at");
    if (!strcmp(kind, "manual"))
        return 0;
    if (!strcmp(kind, "once")) {
        if (js_once(js_text(cfg, "run_at"), due) || *due < 1)
            return -1;
    } else if (!strcmp(kind, "cron")) {
        const char *zone = js_text(job, "schedule_timezone");
        if (!*zone)
            zone = js_text(cfg, "timezone");
        if (js_cron(js_text(cfg, "expression"), zone, now, due))
            return -1;
    } else
        return -1;
    if (!json_is_true(json_object_get(job, "enabled"))) {
        *due = 0;
        return 0;
    }
    char stamp[32];
    js_now(*due, stamp);
    return json_object_set_new(job, "next_run_at", json_string(stamp));
}
int js_due(sqlite3 *db, int startup) {
    time_t now = time(NULL);
    json_t *job = js_one(
        db, "SELECT doc FROM jobs WHERE due>0 AND due<=unixepoch() ORDER BY due,rowid LIMIT 1", NULL);
    if (!job)
        return 0;
    time_t due = 0, scheduled = now;
    js_once(js_text(job, "next_run_at"), &scheduled);
    const char *kind = js_text(job, "trigger_type");
    int once = !strcmp(kind, "once");
    int bad = js_sql(db, "BEGIN IMMEDIATE");
    if (!bad && (!startup || !strcmp(js_text(job, "misfire_policy"), "run"))) {
        // Go labels autonomous runs "schedule", not the job's trigger type.
        // Retain the historical labels for existing program and text jobs.
        int named = !strcmp(js_text(job, "runner_type"), "llm") &&
                    json_object_get(json_object_get(job, "runner_config"), "agent_name");
        json_t *r = js_queue(db, job, named ? "schedule" : kind, scheduled);
        json_decref(r);
    }
    if (once)
        json_object_set_new(job, "enabled", json_false());
    if (!bad && schedule(job, now, &due)) {
        json_object_set_new(job, "enabled", json_false());
        json_object_del(job, "next_run_at");
        due = 0;
    }
    if (!bad)
        bad = js_put(db, "jobs", job, due) || js_sql(db, "COMMIT");
    if (bad)
        js_sql(db, "ROLLBACK");
    json_decref(job);
    return bad ? -1 : 1;
}
static json_t *query(const char *raw) {
    json_t *q = json_object();
    struct evkeyvalq fields = {0};
    if (!*raw)
        return q;
    if (evhttp_parse_query_str(raw, &fields)) {
        json_decref(q);
        return NULL;
    }
    for (struct evkeyval *it = fields.tqh_first; it; it = it->next.tqe_next) {
        if (json_object_get(q, it->key) || json_object_set_new(q, it->key, json_string(it->value))) {
            json_decref(q);
            q = NULL;
            break;
        }
    }
    evhttp_clear_headers(&fields);
    return q;
}
static json_t *cancel(sqlite3 *db, json_t *run) {
    const char *s = js_text(run, "status");
    if (!strcmp(s, "queued") || !strcmp(s, "claimed")) {
        if (js_finish(db, run, "cancelled", -1, "", "", 0, 0))
            return NULL;
    } else if (!strcmp(s, "running")) {
        json_object_set_new(run, "status", json_string("cancel_requested"));
        if (js_put(db, "runs", run, 0) ||
            js_event(db, js_text(run, "id"), "cancel_requested", "Cancellation requested"))
            return NULL;
    }
    return json_incref(run);
}
#define FAIL(c)                                                                                         \
    do {                                                                                                \
        *code = c;                                                                                      \
        goto done;                                                                                      \
    } while (0)
static json_t *dispatch(sqlite3 *db, json_t *req, int *code) {
    const char *op = js_text(req, "action"), *id = js_text(req, "id");
    json_t *out = NULL, *prior = NULL, *job = NULL, *patch = NULL, *active = NULL;
    json_t *q = query(js_text(req, "query"));
    *code = 200;
    if (!q)
        FAIL(400);
    if (!strcmp(op, "list") || !strcmp(op, "runs") || !strcmp(op, "run-events")) {
        out = js_list(db, op, id, q);
        if (!out)
            FAIL(400);
        goto done;
    }
    int run = !strncmp(op, "run-", 4);
    if (*id) {
        prior =
            js_one(db, run ? "SELECT doc FROM runs WHERE id=?" : "SELECT doc FROM jobs WHERE id=?", id);
        if (!prior)
            FAIL(404);
    }
    if (!strcmp(op, "get") || !strcmp(op, "run-get")) {
        out = json_incref(prior);
        goto done;
    }
    if (!strcmp(op, "run-cancel")) {
        out = cancel(db, prior);
        goto done;
    }
    if (!strcmp(op, "trigger")) {
        out = js_queue(db, prior, "manual", time(NULL));
        if (!out)
            FAIL(409);
        *code = 202;
        goto done;
    }
    active = js_one(db,
                    "SELECT doc FROM runs WHERE job=? AND status IN "
                    "('queued','claimed','running','cancel_requested') LIMIT 1",
                    id);
    if (!strcmp(op, "delete")) {
        if (active) {
            if (strcmp(js_text(q, "cancel_active"), "true"))
                FAIL(409);
            json_t *r = cancel(db, active);
            if (!r)
                FAIL(500);
            json_decref(r);
        }
        sqlite3_stmt *s = NULL;
        if (sqlite3_prepare_v2(db, "DELETE FROM jobs_v2 WHERE id=?", -1, &s, NULL) != SQLITE_OK)
            FAIL(500);
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT);
        int rc = sqlite3_step(s);
        sqlite3_finalize(s);
        if (rc != SQLITE_DONE)
            FAIL(500);
        out = json_pack("{s:b,s:s}", "deleted", 1, "id", id);
        goto done;
    }
    if (!strcmp(op, "pause") || !strcmp(op, "resume"))
        patch = json_pack("{s:b}", "enabled", !strcmp(op, "resume"));
    else
        patch = json_loads(js_text(req, "body"), JSON_REJECT_DUPLICATES, NULL);
    if (!patch || !json_is_object(patch))
        FAIL(400);
    if (active && !strcmp(op, "update") &&
        (json_object_get(patch, "runner_type") || json_object_get(patch, "runner_config")))
        FAIL(409);
    job = js_merge(prior, patch);
    if (!job)
        FAIL(400);
    time_t now = time(NULL), due = 0;
    char stamp[32];
    js_now(now, stamp);
    if (!prior) {
        char key[40];
        if (js_id("job_", key))
            FAIL(500);
        json_object_set_new(job, "id", json_string(key));
        json_object_set_new(job, "created_at", json_string(stamp));
        *code = 201;
    }
    json_object_set_new(job, "updated_at", json_string(stamp));
    if (!*js_text(job, "name") || !json_is_object(json_object_get(job, "runner_config")) ||
        schedule(job, now, &due))
        FAIL(400);
    if (js_put(db, "jobs", job, due))
        FAIL(500);
    out = json_incref(job);
done:
    json_decref(q);
    json_decref(active);
    json_decref(prior);
    json_decref(job);
    json_decref(patch);
    if (!out && *code < 400)
        *code = 500;
    return out;
}
json_t *js_dispatch(sqlite3 *db, json_t *req, int *code) {
    if (js_sql(db, "BEGIN IMMEDIATE")) {
        *code = 503;
        return NULL;
    }
    json_t *res = dispatch(db, req, code);
    if (!res || js_sql(db, "COMMIT")) {
        js_sql(db, "ROLLBACK");
        if (res) {
            json_decref(res);
            *code = 500;
        }
        return NULL;
    }
    return res;
}
