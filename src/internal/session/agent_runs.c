#define _GNU_SOURCE
#include "internal/session/db.h"
#include "macos/compat.h"

#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/random.h>
#endif

#define TERMINAL "('completed','turn_limit','cancelled','interrupted','failed')"
#define ACTIVE "('queued','running','awaiting_approval')"
#define NOW "strftime('%Y-%m-%dT%H:%M:%fZ','now')"

#ifdef __linux__
static bool process_start(pid_t pid, char start[32], bool *missing) {
    char path[64], line[4096];
    snprintf(path, sizeof(path), "/proc/%ld/stat", (long)pid);
    FILE *f = fopen(path, "r");
    *missing = !f && errno == ENOENT;
    if (!f) return false;
    bool read = fgets(line, sizeof(line), f) != NULL;
    fclose(f);
    if (!read) return false;
    char *tail = strrchr(line, ')'), *next = NULL;
    if (!tail) return false;
    char *field = strtok_r(tail + 1, " \n", &next);
    for (int i = 0; i < 19 && field; ++i) field = strtok_r(NULL, " \n", &next);
    if (!field || !*field || strlen(field) >= 32 || strspn(field, "0123456789") != strlen(field)) return false;
    strcpy(start, field);
    return true;
}
#endif

static bool hostname(char host[256]) {
    return gethostname(host, 256) == 0 && memchr(host, 0, 256) && *host && !strchr(host, ':');
}

static void current_owner(char owner[320]) {
    char host[256] = "", start[32] = "unknown";
    if (!hostname(host)) host[0] = 0;
#ifdef __linux__
    bool missing;
    (void)process_start(getpid(), start, &missing);
#else
    // Non-Linux Go only tests whether the PID still exists. Retain a distinct
    // token as metadata, without trusting it as evidence of PID reuse.
    struct timespec now;
    if (!clock_gettime(CLOCK_REALTIME, &now))
        snprintf(start, sizeof(start), "%lld%09ld", (long long)now.tv_sec, now.tv_nsec);
#endif
    snprintf(owner, 320, "%s:%ld:%s", host, (long)getpid(), start);
}

static bool owner_terminated(const char *owner) {
    char host[256];
    if (!owner || !hostname(host)) return false;
    size_t n = strlen(host);
    if (strncmp(owner, host, n) || owner[n] != ':') return false;
    const char *digits = owner + n + 1;
    if (*digits < '0' || *digits > '9') return false;
    char *end;
    errno = 0;
    long pid = strtol(digits, &end, 10);
    if (errno || pid <= 0 || pid > INT_MAX || *end != ':' || !end[1] || strchr(end + 1, ':')) return false;
#ifdef __linux__
    bool missing;
    char start[32];
    // Go checks exact start identity on Linux; never infer death from age.
    if (process_start((pid_t)pid, start, &missing))
        return strcmp(end + 1, "unknown") != 0 && strcmp(end + 1, start) != 0;
    return missing;
#else
    return kill((pid_t)pid, 0) < 0 && errno == ESRCH;
#endif
}

static const char *text(json_t *obj, const char *key) {
    return json_string_value(json_object_get(obj, key));
}

static bool bind_text(sqlite3_stmt *stmt, int index, const char *value) {
    return value && sqlite3_bind_text(stmt, index, value, -1, SQLITE_TRANSIENT) == SQLITE_OK;
}

// The caller holds the same broker write transaction as the run insertion.
// A branch exclusion reserves a spelling without exposing another parent's ID.
static json_t *agent_handle(sqlite3 *db, const char *parent, const char *child, bool reserve) {
    sqlite3_stmt *stmt = NULL;
    json_t *result = NULL;
    bool ok = sqlite3_prepare_v2(db, "SELECT handle FROM main.session_agent_handles "
        "WHERE parent_session_id=? AND child_session_id=?", -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, parent) && bind_text(stmt, 2, child);
    int rc = ok ? sqlite3_step(stmt) : SQLITE_ERROR;
    if (rc == SQLITE_ROW) result = json_string((const char *)sqlite3_column_text(stmt, 0));
    sqlite3_finalize(stmt);
    if (rc != SQLITE_DONE) return result;
    if (!reserve) return json_string("");

    static const char alphabet[] = "0123456789abcdefghjkmnpqrstvwxyz";
    stmt = NULL;
    if (sqlite3_prepare_v2(db, "INSERT INTO main.session_agent_handles(parent_session_id,handle,child_session_id) "
        "SELECT ?1,?2,?3 WHERE EXISTS (SELECT 1 FROM main.sessions WHERE id=?1) "
        "ON CONFLICT(parent_session_id,handle) DO NOTHING", -1, &stmt, NULL) != SQLITE_OK ||
        !bind_text(stmt, 1, parent) || !bind_text(stmt, 3, child)) goto done;
    for (int i = 0; i < 5; ++i) {
        unsigned char bytes[4];
        if (getrandom(bytes, sizeof(bytes), 0) != (ssize_t)sizeof(bytes)) goto done;
        char handle[6] = {'a', alphabet[bytes[0] & 31], alphabet[bytes[1] & 31],
            alphabet[bytes[2] & 31], alphabet[bytes[3] & 31], 0};
        if (!bind_text(stmt, 2, handle) || sqlite3_step(stmt) != SQLITE_DONE) goto done;
        if (sqlite3_changes(db)) { result = json_string(handle); goto done; }
        if (sqlite3_reset(stmt) != SQLITE_OK) goto done;
    }
    result = json_string("");
done:
    sqlite3_finalize(stmt);
    return result;
}

/* Replay checkpoints are stored inside Go's existing metadata table so
 * sessions.db never acquires extra non-Go tables that break Go doctor checks. */
static bool put_history(sqlite3 *db, const char *child, json_t *in, const char *history) {
    if (!history) return true;
    if (strlen(history) > 512 * 1024) return false;
    json_t *envelope = json_pack("{s:I,s:s}", "generation",
        (json_int_t)json_integer_value(json_object_get(in, "run_generation")),
        "body", history);
    char *wire = envelope ? json_dumps(envelope, JSON_COMPACT) : NULL;
    json_decref(envelope);
    if (!wire) return false;
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db,
        "INSERT INTO main.metadata(key,value) VALUES('blood.agent_history.'||?1,?2) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, child) && bind_text(stmt, 2, wire) &&
        sqlite3_step(stmt) == SQLITE_DONE;
    free(wire);
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static json_t *get_history(sqlite3 *db, json_t *in, const char *parent, const char *child) {
    sqlite3_int64 generation = json_integer_value(json_object_get(in, "run_generation"));
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db,
        "SELECT m.value FROM main.metadata m JOIN main.session_agent_runs r "
        "ON m.key='blood.agent_history.'||r.child_session_id "
        "WHERE r.parent_session_id=? AND r.child_session_id=? AND r.run_generation=?",
        -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, parent) && bind_text(stmt, 2, child) &&
        sqlite3_bind_int64(stmt, 3, generation) == SQLITE_OK;
    int rc = ok ? sqlite3_step(stmt) : SQLITE_ERROR;
    json_t *out = NULL;
    if (rc == SQLITE_ROW) {
        const char *raw = (const char *)sqlite3_column_text(stmt, 0);
        int raw_len = sqlite3_column_bytes(stmt, 0);
        json_t *doc = raw ? json_loadb(raw, (size_t)raw_len, JSON_REJECT_DUPLICATES, NULL) : NULL;
        json_t *gen = json_object_get(doc, "generation");
        json_t *body = json_object_get(doc, "body");
        if (json_is_integer(gen) && json_integer_value(gen) == generation &&
            json_is_string(body) && json_string_length(body) <= 512 * 1024)
            out = json_incref(body);
        else
            out = json_string("");
        json_decref(doc);
        sqlite3_finalize(stmt);
        return out;
    }
    sqlite3_finalize(stmt);
    if (rc != SQLITE_DONE) return NULL;
    /* Read-only compatibility fallback if an older DB already had blood_agent_history. */
    stmt = NULL;
    ok = sqlite3_prepare_v2(db, "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='blood_agent_history'", -1, &stmt, NULL) == SQLITE_OK;
    int exists = ok ? sqlite3_step(stmt) : SQLITE_ERROR;
    if (sqlite3_finalize(stmt) != SQLITE_OK) return NULL;
    if (exists == SQLITE_DONE) return json_string("");
    if (exists != SQLITE_ROW) return NULL;
    stmt = NULL;
    ok = sqlite3_prepare_v2(db, "SELECT body FROM main.blood_agent_history h JOIN main.session_agent_runs r USING(child_session_id) "
        "WHERE r.parent_session_id=? AND r.child_session_id=? AND h.generation=? AND h.generation=r.run_generation", -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, parent) && bind_text(stmt, 2, child) &&
        sqlite3_bind_int64(stmt, 3, generation) == SQLITE_OK;
    rc = ok ? sqlite3_step(stmt) : SQLITE_ERROR;
    out = rc == SQLITE_DONE ? json_string("") : rc == SQLITE_ROW && sqlite3_column_bytes(stmt,0) <= 512 * 1024 ?
        json_string((const char *)sqlite3_column_text(stmt,0)) : NULL;
    sqlite3_finalize(stmt);
    return out;
}

static json_t *put(sqlite3 *db, json_t *in, const char *parent, const char *child) {
    const char *status = text(in, "status");
    if (!status || (strcmp(status,"queued") && strcmp(status,"running") && strcmp(status,"awaiting_approval") &&
        strcmp(status,"completed") && strcmp(status,"turn_limit") && strcmp(status,"cancelled") &&
        strcmp(status,"interrupted") && strcmp(status,"failed"))) return NULL;
    // Decode only fixed, typed packet keys. Keep any delivery acknowledgement
    // and explicit label update when a same-generation snapshot arrives late.
    static const char sql[] =
        "INSERT INTO main.session_agent_runs(child_session_id,parent_session_id,agent_name,label,prompt,model,"
        "base_dir,parent_response_id,run_generation,notify_when_done,notify_origin,wake_suppressed,started,"
        "run_status,stop_reason,turns_used,turns_granted,output,error,owner_instance_id,updated_at) VALUES ("
        "?1,?2,?3->>'agent_name',?3->>'label',?3->>'prompt',?3->>'model',?3->>'base_dir',?3->>'parent_response_id',"
        "?3->>'run_generation',?3->>'notify_when_done',?3->>'notify_origin',?3->>'wake_suppressed',?3->>'started',"
        "?3->>'status',?3->>'stop_reason',?3->>'turns_used',?3->>'turns_granted',?3->>'output',?3->>'error',?4," NOW ") "
        "ON CONFLICT(child_session_id) DO UPDATE SET "
        "label=CASE WHEN excluded.run_generation!=run_generation OR (?3->>'label_commit'=1 "
        "AND owner_instance_id=excluded.owner_instance_id) THEN excluded.label ELSE label END,"
        "prompt=excluded.prompt,model=excluded.model,base_dir=excluded.base_dir,parent_response_id=excluded.parent_response_id,"
        "run_generation=excluded.run_generation,notify_when_done=excluded.notify_when_done,notify_origin=excluded.notify_origin,"
        "wake_suppressed=CASE WHEN excluded.run_generation!=run_generation THEN excluded.wake_suppressed "
        "ELSE MAX(excluded.wake_suppressed,wake_suppressed) END,"
        "notified_at=CASE WHEN excluded.run_generation!=run_generation THEN NULL ELSE notified_at END,"
        "collected_at=CASE WHEN excluded.run_generation!=run_generation THEN NULL ELSE collected_at END,"
        "started=excluded.started,run_status=excluded.run_status,stop_reason=excluded.stop_reason,"
        "turns_used=excluded.turns_used,turns_granted=excluded.turns_granted,output=excluded.output,error=excluded.error,"
        "owner_instance_id=excluded.owner_instance_id,updated_at=excluded.updated_at "
        "WHERE excluded.parent_session_id=parent_session_id AND excluded.run_generation>=run_generation "
        "AND (coalesce(?3->>'begin_generation',0)=0 OR excluded.run_generation=run_generation+1) "
        "AND (excluded.run_generation!=run_generation OR run_status NOT IN " TERMINAL " OR excluded.run_status NOT IN " ACTIVE ") "
        "RETURNING run_generation";
    sqlite3_stmt *stmt = NULL;
    char owner[320];
    current_owner(owner);
    char *wire = json_dumps(in, JSON_COMPACT);
    bool ok = wire && sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, child) && bind_text(stmt, 2, parent) && bind_text(stmt, 3, wire) && bind_text(stmt, 4, owner);
    int rc = ok ? sqlite3_step(stmt) : SQLITE_ERROR;
    bool saved = rc == SQLITE_ROW;
    if (saved) rc = sqlite3_step(stmt);
    free(wire);
    if (sqlite3_finalize(stmt) != SQLITE_OK || rc != SQLITE_DONE) return NULL;
    if (!saved && json_is_true(json_object_get(in,"begin_generation"))) return NULL;
    if (saved && !put_history(db,child,in,text(in,"child_history"))) return NULL;
    const char *active = text(in,"active_model");
    if (saved && ((active && *active) || json_is_true(json_object_get(in,"begin_generation")))) {
        sqlite3_stmt *meta = NULL;
        json_t *handover = json_object_get(in,"model_handover");
        json_t *packet = json_pack("{s:O,s:s}","model_handover",handover ? handover : json_null(),
                                  "active_model",active ? active : "");
        char *body = packet ? json_dumps(packet,JSON_COMPACT) : NULL;
        json_decref(packet);
        bool wrote = body && sqlite3_prepare_v2(db,"INSERT INTO main.metadata(key,value) VALUES("
            "'blood.agent_route.'||?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value",-1,&meta,NULL) == SQLITE_OK &&
            bind_text(meta,1,child) && bind_text(meta,2,body) && sqlite3_step(meta) == SQLITE_DONE;
        free(body);
        if (sqlite3_finalize(meta) != SQLITE_OK || !wrote) return NULL;
    }
    return agent_handle(db, parent, child, saved);
}

static json_t *list(sqlite3 *db, const char *parent, size_t budget) {
    static const char sql[] =
        "SELECT json_object('agent_id',r.child_session_id,'parent_session_id',r.parent_session_id,"
        "'parent_response_id',parent_response_id,'agent_name',agent_name,'label',label,'handle',coalesce(h.handle,''),"
        "'prompt',prompt,'model',model,'base_dir',base_dir,'run_generation',run_generation,"
        "'notify_when_done',json(CASE WHEN notify_when_done!=0 THEN 'true' ELSE 'false' END),"
        "'notify_origin',notify_origin,'wake_suppressed',json(CASE WHEN wake_suppressed!=0 THEN 'true' ELSE 'false' END),"
        "'started',json(CASE WHEN started!=0 THEN 'true' ELSE 'false' END),"
        "'status',run_status,'stop_reason',stop_reason,'turns_used',turns_used,'turns_granted',turns_granted,"
        "'output',output,'error',error,'owner_instance_id',owner_instance_id,'last_activity',CAST(updated_at AS TEXT),"
        "'notified_at',coalesce(CAST(notified_at AS TEXT),''),'collected_at',coalesce(CAST(collected_at AS TEXT),''),"
        "'model_handover',json(meta.value)->'model_handover','active_model',coalesce(meta.value->>'active_model','')),"
        "run_status IN " ACTIVE " FROM main.session_agent_runs r LEFT JOIN main.session_agent_handles h "
        "ON h.parent_session_id=r.parent_session_id AND h.child_session_id=r.child_session_id "
        "LEFT JOIN main.metadata meta ON meta.key='blood.agent_route.'||r.child_session_id "
        "WHERE r.parent_session_id=? ORDER BY updated_at DESC";
    sqlite3_stmt *stmt = NULL;
    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (!rows || sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK || !bind_text(stmt, 1, parent)) goto done;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *wire = (const char *)sqlite3_column_text(stmt, 0);
        size_t n = sqlite3_column_bytes(stmt, 0);
        if (!wire || n >= budget) break;
        budget -= n + 1;
        json_t *row = json_loadb(wire, n, JSON_REJECT_DUPLICATES, NULL);
        if (!row) break;
        if (sqlite3_column_int(stmt, 1) && owner_terminated(text(row, "owner_instance_id"))) {
            if (json_object_set_new(row, "status", json_string("interrupted")) ||
                (strcmp(text(row, "stop_reason"), "parent_stopped") &&
                 json_object_set_new(row, "stop_reason", json_string("host_restarted")))) {
                json_decref(row);
                break;
            }
        }
        if (json_array_append_new(rows, row)) break;
    }
done:
    if (sqlite3_finalize(stmt) == SQLITE_OK && rc == SQLITE_DONE) return rows;
    json_decref(rows);
    return NULL;
}

static void expired_owner(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    (void)argc;
    sqlite3_result_int(ctx, owner_terminated((const char *)sqlite3_value_text(args[0])));
}

#define SETTLE_RECOVERED "run_status=CASE WHEN run_status IN " ACTIVE " THEN 'interrupted' ELSE run_status END," \
    "stop_reason=CASE WHEN run_status IN " ACTIVE " AND stop_reason!='parent_stopped' THEN 'host_restarted' ELSE stop_reason END,"
#define OBSERVABLE " AND (run_status IN " TERMINAL " OR (run_status IN " ACTIVE " AND blood_agent_owner_gone(owner_instance_id)))"

static json_t *mark(sqlite3 *db, const char *op, json_t *in, const char *parent, const char *child) {
    bool suppress = !strcmp(op, "agent_suppress");
    if (!suppress && sqlite3_create_function_v2(db, "blood_agent_owner_gone", 1,
        SQLITE_UTF8 | SQLITE_DIRECTONLY, NULL, expired_owner, NULL, NULL, NULL) != SQLITE_OK) return NULL;
    const char *sql = suppress ?
        "WITH RECURSIVE tree(id) AS (SELECT ?1 UNION SELECT child_session_id FROM main.session_agent_runs "
        "JOIN tree ON parent_session_id=tree.id) UPDATE main.session_agent_runs SET wake_suppressed=1 "
        "WHERE parent_session_id IN tree AND notified_at IS NULL AND collected_at IS NULL" :
        !strcmp(op, "agent_notify") ?
        "UPDATE main.session_agent_runs SET " SETTLE_RECOVERED "notified_at=" NOW " WHERE parent_session_id=? AND child_session_id=? "
        "AND run_generation=? AND notified_at IS NULL AND collected_at IS NULL AND wake_suppressed=0 "
        "AND stop_reason!='parent_stopped'" OBSERVABLE :
        "UPDATE main.session_agent_runs SET " SETTLE_RECOVERED "collected_at=" NOW " WHERE parent_session_id=? AND child_session_id=? "
        "AND run_generation=? AND collected_at IS NULL" OBSERVABLE;
    sqlite3_stmt *stmt = NULL;
    json_t *generation = json_object_get(in, "run_generation");
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK && bind_text(stmt, 1, parent) &&
        (suppress || (bind_text(stmt, 2, child) && json_is_integer(generation) &&
             sqlite3_bind_int64(stmt, 3, json_integer_value(generation)) == SQLITE_OK)) && sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok ? json_boolean(sqlite3_changes(db) != 0) : NULL;
}

/* These run inside the store broker's transaction. The parent and each
 * exact generation are checked again under the writer lock. */
static bool watch_change(sqlite3 *db, const char *sql, const char *parent, const char *wire) {
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, parent) && (!wire || bind_text(stmt, 2, wire)) && sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static json_t *watches(sqlite3 *db, const char *op, json_t *in, const char *parent) {
    const char *sql = NULL;
    if (!strcmp(op, "agent_watch_list")) {
        sqlite3_stmt *stmt = NULL;
        // SQLite can drop the JSON subtype of a subquery result, which would
        // quote targets as a string. json() restores it.
        sql = "SELECT json_group_array(json_object('watch_id',watch_id,'parent_session_id',parent_session_id,"
            "'mode',mode,'fail_fast',json(CASE WHEN fail_fast THEN 'true' ELSE 'false' END),'note',note,'targets',"
            "json((SELECT json_group_array(json_object('agent_id',child_session_id,'run_generation',run_generation)) FROM "
            "(SELECT * FROM main.session_agent_watch_targets t WHERE t.watch_id=w.watch_id ORDER BY position))))) "
            "FROM (SELECT * FROM main.session_agent_watches WHERE parent_session_id=?1 AND state='pending' "
            "AND wake_suppressed=0 ORDER BY created_at,watch_id) w "
            "WHERE EXISTS(SELECT 1 FROM main.sessions WHERE id=?1 AND NOT archived)";
        bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK && bind_text(stmt, 1, parent);
        json_t *out = ok && sqlite3_step(stmt) == SQLITE_ROW ?
            json_loads((const char *)sqlite3_column_text(stmt, 0), JSON_REJECT_DUPLICATES, NULL) : NULL;
        sqlite3_finalize(stmt);
        return out;
    }
    char *wire = json_dumps(in, JSON_COMPACT);
    if (!wire) return NULL;
    bool ok = false;
    if (!strcmp(op, "agent_watch_put")) {
        size_t n = json_array_size(json_object_get(in, "targets"));
        const char *mode = text(in, "mode");
        const char *id = text(in, "watch_id");
        sql = "INSERT INTO main.session_agent_watches(watch_id,parent_session_id,mode,fail_fast,note,created_at,updated_at) "
            "SELECT ?2->>'watch_id',?1,?2->>'mode',?2->>'fail_fast',?2->>'note'," NOW "," NOW
            " WHERE EXISTS (SELECT 1 FROM main.sessions WHERE id=?1 AND NOT archived)";
        ok = n > 0 && id && *id && mode && (!strcmp(mode, "any") || !strcmp(mode, "all")) &&
            watch_change(db, sql, parent, wire) && sqlite3_changes(db) == 1;
        sql = "INSERT INTO main.session_agent_watch_targets(watch_id,position,child_session_id,run_generation) "
            "SELECT ?2->>'watch_id',j.key,r.child_session_id,r.run_generation FROM json_each(?2,'$.targets') j "
            "JOIN main.session_agent_runs r ON r.child_session_id=j.value->>'agent_id' "
            "AND r.run_generation=j.value->>'run_generation' AND r.parent_session_id=?1";
        ok = ok && watch_change(db, sql, parent, wire) && (size_t)sqlite3_changes(db) == n;
    } else if (!strcmp(op, "agent_watch_retire")) {
        sql = "DELETE FROM main.session_agent_watch_targets WHERE watch_id IN (SELECT watch_id FROM main.session_agent_watches "
            "WHERE parent_session_id=?1 AND watch_id=?2->>'watch_id' AND state='pending' AND wake_suppressed=0)";
        ok = watch_change(db, sql, parent, wire) && watch_change(db,
            "DELETE FROM main.session_agent_watches WHERE parent_session_id=?1 AND watch_id=?2->>'watch_id' "
            "AND state='pending' AND wake_suppressed=0", parent, wire);
    } else if (!strcmp(op, "agent_wake_claim")) {
        size_t n = json_array_size(json_object_get(in, "events"));
        size_t w = json_array_size(json_object_get(in, "watches"));
        sql = "UPDATE main.session_agent_watches AS a SET state='notified',updated_at=" NOW ",notified_at=" NOW
            " WHERE a.parent_session_id=?1 AND a.state='pending' AND a.wake_suppressed=0 "
            "AND a.watch_id IN (SELECT value FROM json_each(?2,'$.watches')) AND NOT EXISTS "
            "(SELECT 1 FROM main.session_agent_watch_targets t JOIN main.session_agent_runs r USING(child_session_id) "
            "WHERE t.watch_id=a.watch_id AND r.run_generation>t.run_generation)";
        ok = n && watch_change(db, sql, parent, wire) && (size_t)sqlite3_changes(db) == w &&
            sqlite3_create_function_v2(db, "blood_agent_owner_gone", 1, SQLITE_UTF8 | SQLITE_DIRECTONLY,
                NULL, expired_owner, NULL, NULL, NULL) == SQLITE_OK;
        sql = "UPDATE main.session_agent_runs SET " SETTLE_RECOVERED "notified_at=" NOW
            " WHERE parent_session_id=?1 AND notified_at IS NULL AND collected_at IS NULL AND wake_suppressed=0 "
            "AND stop_reason!='parent_stopped' AND EXISTS(SELECT 1 FROM main.sessions WHERE id=?1 AND NOT archived) "
            "AND EXISTS(SELECT 1 FROM json_each(?2,'$.events') j WHERE child_session_id=j.value->>'agent_id' "
            "AND run_generation=j.value->>'run_generation')" OBSERVABLE;
        ok = ok && watch_change(db, sql, parent, wire) && (size_t)sqlite3_changes(db) == n;
    }
    free(wire);
    return ok ? json_true() : NULL;
}

json_t *session_agent_runs(sqlite3 *db, const char *op, json_t *in, size_t budget) {
    const char *parent = text(in, "parent_session_id");
    if (!parent || !*parent) return NULL;
    if (!strcmp(op, "agent_list")) return list(db, parent, budget);
    if (!strncmp(op, "agent_watch_", 12) || !strcmp(op, "agent_wake_claim")) return watches(db, op, in, parent);
    if (!strcmp(op, "agent_suppress") && !watch_change(db,
        "WITH RECURSIVE tree(id) AS (SELECT ?1 UNION SELECT child_session_id FROM main.session_agent_runs "
        "JOIN tree ON parent_session_id=tree.id) UPDATE main.session_agent_watches SET wake_suppressed=1,"
        "updated_at=" NOW " WHERE parent_session_id IN tree AND state='pending'", parent, NULL)) return NULL;
    const char *child = text(in, "agent_id");
    if (!strcmp(op, "agent_suppress")) return mark(db, op, in, parent, child);
    if (!child || !*child || !strcmp(parent, child)) return NULL;
    if (!strcmp(op, "agent_put")) return put(db, in, parent, child);
    if (!strcmp(op, "agent_history")) return get_history(db, in, parent, child);
    return mark(db, op, in, parent, child);
}

/* Render a session row for the sidebar. */
char *session_sidebar_label(const char *title, int pinned, int unread);
char *session_sidebar_label(const char *title, int pinned, int unread) {
    char *out = malloc(256);
    if (!out) return NULL;
    snprintf(out, 256, "%s%s%s", pinned ? "* " : "", title && *title ? title : "Untitled", unread ? " (new)" : "");
    return out;
}
