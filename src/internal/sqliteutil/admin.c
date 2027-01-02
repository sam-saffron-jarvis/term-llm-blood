#define _GNU_SOURCE
#include "internal/sqliteutil/store.h"
#include "internal/sqliteutil/schema.inc"
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <errno.h>
int db_exec(sqlite3 *db, const char *sql) {
    return sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK ? 0 : -1;
}
int db_num(sqlite3 *db, const char *sql) {
    sqlite3_stmt *q = NULL;
    int n = -1;
    if (sqlite3_prepare_v2(db, sql, -1, &q, NULL) == SQLITE_OK && sqlite3_step(q) == SQLITE_ROW &&
        sqlite3_column_type(q, 0) == SQLITE_INTEGER) {
        sqlite3_int64 v = sqlite3_column_int64(q, 0);
        if (v >= 0 && v <= INT32_MAX && sqlite3_step(q) == SQLITE_DONE)
            n = v;
    }
    return sqlite3_finalize(q) ? -1 : n;
}
int db_table(sqlite3 *db, const char *name) {
    char *sql =
        sqlite3_mprintf("SELECT COUNT(*) FROM main.sqlite_schema WHERE type='table' AND name=%Q", name);
    if (!sql)
        return -1;
    int n = db_num(db, sql);
    sqlite3_free(sql);
    return n;
}
int db_fresh(sqlite3 *db, const char *kind) {
    if (!strcmp(kind, "jobs"))
        return db_exec(db, ddl_jobs);
    if (!strcmp(kind, "sessions"))
        return db_exec(db, ddl_sessions);
    if (!strcmp(kind, "proxy"))
        return db_exec(db, ddl_proxy);
    return -1;
}
int db_job_indexes(sqlite3 *db) { return db_exec(db, ddl_job_indexes); }
int db_job_marker(sqlite3 *db) { return db_exec(db, ddl_job_marker); }
int db_current(sqlite3 *db, const char *kind) {
    if (db_num(db, "PRAGMA application_id") != 0)
        return -1;
    if (!strcmp(kind, "jobs"))
        return db_job_version(db) == 2 && db_num(db, req_jobs) == 1 ? 0 : -1;
    if (!strcmp(kind, "sessions"))
        return db_num(db, "SELECT CASE WHEN id=1 THEN version END FROM schema_version") == 87 &&
                       db_num(db, req_sessions) == 1
                   ? 0
                   : -1;
    if (!strcmp(kind, "proxy"))
        return db_num(db, "PRAGMA user_version") == 17 && db_num(db, req_proxy) == 1 &&
                       db_num(db, "SELECT count(*) FROM configuration WHERE id=1 AND revision>=0 AND "
                                   "json_valid(data)") == 1
                   ? 0
                   : -1;
    return -1;
}
// ALTER-based migrations can legitimately reorder columns. Compare by
// name rather than ordinal position and require each canonical index key.
static const char *shape_sql =
    "SELECT * FROM (SELECT 'C' as kind,s.name as object,c.name AS item,c.type AS def,c.[notnull] AS "
    "nn,c.pk AS primary_key,c.hidden AS hide,coalesce(c.dflt_value,'<null>') AS fallback FROM "
    "main.sqlite_schema s JOIN pragma_table_xinfo(s.name) c WHERE s.type='table' AND s.name NOT LIKE "
    "'sqlite_%' AND s.name NOT GLOB 'messages_fts_*' "
    "UNION ALL SELECT 'I',s.name,ifnull(c.name,'<expression>'),c.coll,c.desc,c.key,c.seqno,s.tbl_name "
    "FROM main.sqlite_schema s JOIN pragma_index_xinfo(s.name) c WHERE s.type='index' AND c.key AND "
    "s.name NOT LIKE 'sqlite_%' "
    "UNION ALL SELECT 'F',s.name,c.[from],c.[to],c.on_update,c.on_delete,c.seq,c.[table] FROM "
    "main.sqlite_schema s JOIN pragma_foreign_key_list(s.name) c WHERE s.type='table' AND s.name NOT "
    "LIKE 'sqlite_%' "
    "UNION ALL SELECT 'K',s.name,c.name,c.origin,c.[unique],c.partial,0,'' FROM main.sqlite_schema s "
    "JOIN pragma_index_list(s.name) c WHERE s.type='table' AND c.origin='c' "
    "UNION ALL SELECT 'T',s.name,s.tbl_name,s.type,0,0,0,'' FROM main.sqlite_schema s WHERE s.type IN "
    "('trigger','view')) ORDER BY 1,2,3,4,5,6,7,8";
static int is_canonical_table(sqlite3_stmt *lookup, const char *name) {
    if (!name || sqlite3_reset(lookup) != SQLITE_OK ||
        sqlite3_bind_text(lookup, 1, name, -1, SQLITE_TRANSIENT) != SQLITE_OK)
        return -1;
    int rc = sqlite3_step(lookup);
    if (rc == SQLITE_ROW)
        return 1;
    if (rc == SQLITE_DONE)
        return 0;
    return -1;
}
static int has_extra_virtual_tables(sqlite3 *db) {
    return db_num(db, "SELECT count(*) FROM pragma_table_list WHERE [schema]='main' AND "
                      "type='virtual' AND name<>'messages_fts'") != 0;
}
// The short-lived v38 side-session release added three columns and a self FK.
// Go v39 removes the side rows but leaves all three columns on surviving roots.
// Compare that variant against its own complete shape, never ignore extra fields.
static int session_shape_variant(sqlite3 *db, sqlite3 *fresh) {
    int overlay = db_num(db, "SELECT count(*) FROM pragma_table_xinfo('sessions') "
                              "WHERE name IN ('root_id','kind','side_state')");
    if (!overlay)
        return 0;
    if (overlay != 3 || db_num(db, "SELECT EXISTS(SELECT 1 FROM sessions WHERE kind IS NOT 'root')") != 0)
        return -1;
    return db_exec(fresh, "ALTER TABLE sessions ADD COLUMN root_id TEXT REFERENCES sessions(id);"
                           "ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'root' "
                           "CHECK (kind IN ('root', 'side'));"
                           "ALTER TABLE sessions ADD COLUMN side_state TEXT;");
}
static const char *objects_sql =
    "SELECT type,name,tbl_name FROM main.sqlite_schema "
    "WHERE type IN ('table','view','trigger') AND name NOT LIKE 'sqlite_%' "
    "AND name NOT GLOB 'messages_fts_*' ORDER BY 1,2,3";
// Go term-llm allows extra non-canonical tables (and their own indexes/triggers)
// in sessions.db while keeping all canonical tables, views, and triggers on
// canonical tables strictly validated.
int db_objects_match(sqlite3 *db, const char *kind) {
    sqlite3 *fresh = NULL;
    sqlite3_stmt *x = NULL, *y = NULL, *lookup = NULL;
    int result = -1;
    int allow_extra = !strcmp(kind, "sessions");
    if (sqlite3_open(":memory:", &fresh) || db_fresh(fresh, kind) ||
        (allow_extra && (has_extra_virtual_tables(db) ||
                         sqlite3_prepare_v2(fresh,
                                            "SELECT 1 FROM main.sqlite_schema "
                                            "WHERE type='table' AND name=?1",
                                            -1, &lookup, NULL))) ||
        sqlite3_prepare_v2(fresh, objects_sql, -1, &x, NULL) ||
        sqlite3_prepare_v2(db, objects_sql, -1, &y, NULL))
        goto end;
    for (;;) {
        int b = sqlite3_step(y);
        while (allow_extra && b == SQLITE_ROW) {
            const char *type = (const char *)sqlite3_column_text(y, 0);
            const char *name = (const char *)sqlite3_column_text(y, 1);
            const char *tbl = (const char *)sqlite3_column_text(y, 2);
            const char *owner = NULL;
            if (!type || !name || !tbl)
                goto end;
            if (!strcmp(type, "table"))
                owner = name;
            else if (!strcmp(type, "trigger"))
                owner = tbl;
            if (owner) {
                int canon = is_canonical_table(lookup, owner);
                if (canon < 0)
                    goto end;
                if (canon == 0) {
                    b = sqlite3_step(y);
                    continue;
                }
            }
            break;
        }
        int a = sqlite3_step(x);
        if (a != b)
            break;
        if (a == SQLITE_DONE) {
            result = 0;
            break;
        }
        if (a != SQLITE_ROW)
            break;
        for (int i = 0; i < 3; i++) {
            const char *left = (const char *)sqlite3_column_text(x, i),
                       *right = (const char *)sqlite3_column_text(y, i);
            if (!left || !right || strcmp(left, right))
                goto end;
        }
    }
end:
    sqlite3_finalize(lookup);
    sqlite3_finalize(x);
    sqlite3_finalize(y);
    if (fresh)
        sqlite3_close(fresh);
    return result;
}
int db_shape(sqlite3 *db, const char *kind) {
    sqlite3 *fresh = NULL;
    sqlite3_stmt *x = NULL, *y = NULL, *lookup = NULL;
    int result = -1;
    int allow_extra = !strcmp(kind, "sessions");
    if (sqlite3_open(":memory:", &fresh) || db_fresh(fresh, kind) ||
        (allow_extra && (has_extra_virtual_tables(db) ||
                         session_shape_variant(db, fresh) ||
                         sqlite3_prepare_v2(fresh,
                                            "SELECT 1 FROM main.sqlite_schema "
                                            "WHERE type='table' AND name=?1",
                                            -1, &lookup, NULL))) ||
        sqlite3_prepare_v2(fresh, shape_sql, -1, &x, NULL) ||
        sqlite3_prepare_v2(db, shape_sql, -1, &y, NULL))
        goto end;
    for (;;) {
        int b = sqlite3_step(y);
        while (allow_extra && b == SQLITE_ROW) {
            const char *row_kind = (const char *)sqlite3_column_text(y, 0);
            const char *owner = NULL;
            if (!row_kind)
                goto end;
            if (row_kind[0] == 'C' || row_kind[0] == 'F' || row_kind[0] == 'K')
                owner = (const char *)sqlite3_column_text(y, 1);
            else if (row_kind[0] == 'I')
                owner = (const char *)sqlite3_column_text(y, 7);
            else if (row_kind[0] == 'T') {
                const char *obj_type = (const char *)sqlite3_column_text(y, 3);
                if (obj_type && !strcmp(obj_type, "trigger"))
                    owner = (const char *)sqlite3_column_text(y, 2);
            }
            if (owner) {
                int canon = is_canonical_table(lookup, owner);
                if (canon < 0)
                    goto end;
                if (canon == 0) {
                    b = sqlite3_step(y);
                    continue;
                }
            }
            break;
        }
        int a = sqlite3_step(x);
        if (a != b)
            break;
        if (a == SQLITE_DONE) {
            result = 0;
            break;
        }
        if (a != SQLITE_ROW)
            break;
        for (int i = 0; i < 8; i++) {
            if (sqlite3_column_type(x, i) != sqlite3_column_type(y, i))
                goto end;
            const char *left = (const char *)sqlite3_column_text(x, i),
                       *right = (const char *)sqlite3_column_text(y, i);
            if (!left || !right || strcmp(left, right))
                goto end;
        }
    }
end:
    sqlite3_finalize(lookup);
    sqlite3_finalize(x);
    sqlite3_finalize(y);
    if (fresh)
        sqlite3_close(fresh);
    return result;
}
// Only new private paths or closed, checkpointed files. Never replay a WAL
// or create a journal when inspecting a file. Refuse partial identities.
static int offline(const char *path) {
    const char *suffix[] = {"-wal", "-shm", "-journal"};
    struct stat st;
    for (int i = 0; i < 3; i++) {
        char s[4108];
        snprintf(s, sizeof s, "%s%s", path, suffix[i]);
        if (!lstat(s, &st) || errno != ENOENT)
            return -1;
    }
    return 0;
}
uint64_t term_db_admin(const uint8_t *buf, size_t size) {
    json_t *o = json_loadb((const char *)buf, size, JSON_REJECT_DUPLICATES, NULL);
    const char *path = js_text(o, "path"), *kind = js_text(o, "kind");
    int create = !strcmp(js_text(o, "op"), "init");
    if (!strcmp(js_text(o, "op"), "migrate")) {
        int code = db_copy(kind, path, js_text(o, "dest"));
        int v = !strcmp(kind, "sessions") ? 87 : !strcmp(kind, "jobs") ? 2 : 17;
        json_decref(o);
        return code ? 0 : v;
    }
    if (*path != '/' || strlen(path) > 4096 || offline(path)) {
        json_decref(o);
        return 0;
    }
    int fd = open(
        path, O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | (create ? (O_RDWR | O_CREAT | O_EXCL) : O_RDONLY),
        0600);
    if (fd < 0) {
        json_decref(o);
        return 0;
    }
    struct stat st, id;
    sqlite3 *db = NULL;
    int version = 0;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_uid != geteuid() || (st.st_mode & 077) ||
        st.st_nlink != 1)
        goto done;
    char *uri = sqlite3_mprintf("file:%s?mode=ro&immutable=1", path);
    if (!uri || strpbrk(path, "?#%") ||
        sqlite3_open_v2(create ? path : uri, &db,
                        SQLITE_OPEN_NOFOLLOW |
                            (create ? SQLITE_OPEN_READWRITE : SQLITE_OPEN_READONLY | SQLITE_OPEN_URI),
                        NULL)) {
        sqlite3_free(uri);
        goto done;
    }
    sqlite3_free(uri);
    if (lstat(path, &id) || id.st_ino != st.st_ino || id.st_dev != st.st_dev)
        goto done;
    if (db_exec(db, "PRAGMA trusted_schema=OFF;PRAGMA foreign_keys=ON;") ||
        db_exec(db, create ? "BEGIN IMMEDIATE" : "BEGIN") || (create && db_fresh(db, kind)) ||
        db_current(db, kind) || db_shape(db, kind) || db_integrity(db) || db_exec(db, "COMMIT"))
        goto done;
    version = !strcmp(kind, "sessions") ? 87 : !strcmp(kind, "jobs") ? 2 : 17;
done:
    if (db)
        sqlite3_close(db);
    if (!version && create && !fstat(fd, &st) && !lstat(path, &id) && id.st_dev == st.st_dev &&
        id.st_ino == st.st_ino)
        unlink(path);
    close(fd);
    json_decref(o);
    return version;
}
// Validate pre-existing definitions before recovery. A foreign scheduler
// must not silently execute a different subset of a Go command or policy.
static int runnable(sqlite3 *db) {
    const char *unsafe =
        "SELECT count(*) FROM jobs_v2 j WHERE concurrency_policy!='forbid' OR max_concurrent_runs!=1 OR "
        "timeout_seconds NOT BETWEEN 1 AND 86400 OR misfire_policy NOT IN ('run','skip') OR "
        "(retry_policy IS NOT NULL AND (json_type(retry_policy)!='object' OR EXISTS(SELECT 1 FROM "
        "json_each(j.retry_policy) WHERE key!='max_attempts' OR value!=1))) OR trigger_type NOT IN "
        "('manual','once','cron') OR (next_run_at IS NOT NULL AND db_timestamp(next_run_at) IS NULL) OR "
        "json_type(runner_config)!='object' OR CASE runner_type WHEN 'program' THEN "
        "coalesce(substr(json_extract(runner_config,'$.command'),1,1), '')!='/' OR "
        "coalesce(json_type(runner_config,'$.args'),'array')!='array' OR EXISTS(SELECT 1 FROM "
        "json_each(j.runner_config,'$.args') WHERE type!='text') OR EXISTS(SELECT 1 FROM "
        "json_each(j.runner_config) WHERE key NOT IN ('command','args','cwd','shell') OR (key='shell' "
        "AND type!='false')) WHEN 'llm' THEN CASE WHEN json_type(runner_config,'$.agent_name') "
        "IS NOT NULL THEN "
        // A stored named job must retain explicit authority at rest. The private
        // child also repeats the full definition and current profile checks.
        "json_type(runner_config,'$.agent_name')!='text' OR "
        "trim(json_extract(runner_config,'$.agent_name'))='' OR "
        "json_type(runner_config,'$.instructions') IS NOT 'text' OR "
        "json_type(runner_config,'$.cwd') IS NOT 'text' OR "
        "json_extract(runner_config,'$.cwd') NOT GLOB '/?*' OR "
        "json_extract(runner_config,'$.tools') IS NOT 'read_file' OR "
        "json_array_length(runner_config,'$.read_dir') IS NOT 1 OR "
        "json_extract(runner_config,'$.read_dir[0]') IS NOT json_extract(runner_config,'$.cwd') OR "
        "json_type(runner_config,'$.persist_session') IS NOT 'false' OR "
        "json_type(runner_config,'$.max_turns') IS NOT 'integer' OR "
        "json_extract(runner_config,'$.max_turns') NOT BETWEEN 1 AND 8 OR "
        "EXISTS(SELECT 1 FROM json_each(j.runner_config) WHERE key NOT IN "
        "('agent_name','instructions','cwd','provider','model','tools','read_dir','max_turns',"
        "'persist_session') OR (key IN ('provider','model') AND type!='text')) ELSE "
        "coalesce(json_extract(runner_config,'$.provider'),'ollama')!='ollama' OR "
        "coalesce(json_type(runner_config,'$.instructions'),'')!='text' OR EXISTS(SELECT 1 FROM "
        "json_each(j.runner_config) WHERE key NOT IN ('instructions','provider','model','cwd')) END ELSE 1 "
        "END";
    return db_num(db, unsafe) == 0 ? 0 : -1;
}
int db_job_schema(sqlite3 *db) {
    if (db_register_timestamp(db) || db_num(db, "PRAGMA application_id") != 0 ||
        db_num(db, "PRAGMA user_version") != 0)
        return -1;
    int count = db_num(
        db, "SELECT count(*) FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'");
    if (count == 0) {
        if (db_fresh(db, "jobs"))
            return -1;
    } else if (db_table(db, "jobs_v2_schema_version") == 1) {
        int v = db_job_version(db);
        if (v == 1) {
            if (db_job_indexes(db) ||
                db_exec(db, "UPDATE jobs_v2_schema_version SET version=2 WHERE id=1"))
                return -1;
        } else if (v != 2)
            return -1;
    } else if (count == 3 && db_table(db, "jobs_v2") == 1) {
        if (db_legacy_jobs(db))
            return -1;
    } else if (count == 3 && db_table(db, "jobs") == 1 && db_table(db, "runs") == 1 &&
               db_table(db, "events") == 1 &&
               db_num(db, "SELECT count(*) FROM sqlite_schema WHERE name IN "
                           "('e_run','r_job','r_status','j_due') AND type='index'") == 4) {
        if (db_private_jobs(db))
            return -1;
    } else
        return -1;
    return db_current(db, "jobs") || db_integrity(db) ? -1 : 0;
}
int db_scheduler(sqlite3 *db) {
    return db_job_schema(db) || runnable(db) || db_jobs_view(db) || db_runs_view(db) ||
                   db_events_view(db)
               ? -1
               : 0;
}
