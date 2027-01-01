#include "internal/session/migrate/session_migrate.h"
#include "internal/sqliteutil/store.h"

int migration_exec(sqlite3 *db, const char *sql) {
    return sqlite3_exec(db, sql, NULL, NULL, NULL);
}

/* Queries are fixed, input identifiers are bound, and a missing row is not an error. */
static int exists(sqlite3 *db, const char *sql, const char *table, const char *column, int *out) {
    sqlite3_stmt *q = NULL;
    *out = 0;
    int rc = sqlite3_prepare_v2(db, sql, -1, &q, NULL);
    if (!rc)
        rc = sqlite3_bind_text(q, 1, table, -1, SQLITE_STATIC);
    if (!rc && column)
        rc = sqlite3_bind_text(q, 2, column, -1, SQLITE_STATIC);
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_ROW) {
            *out = 1;
            rc = SQLITE_OK;
        } else if (rc == SQLITE_DONE) {
            rc = SQLITE_OK;
        }
    }
    int end = sqlite3_finalize(q);
    return rc ? rc : end;
}

int migration_has_table(sqlite3 *db, const char *table, int *out) {
    return exists(db, "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=?1 LIMIT 1",
                  table, NULL, out);
}

int migration_has_column(sqlite3 *db, const char *table, const char *column, int *out) {
    return exists(db, "SELECT 1 FROM pragma_table_xinfo(?1,'main') WHERE name=?2 AND hidden=0 LIMIT 1",
                  table, column, out);
}

int migration_add_column(sqlite3 *db, const char *table, const char *column, const char *definition) {
    int found;
    int rc = migration_has_column(db, table, column, &found);
    if (rc || found)
        return rc;
    char *sql = sqlite3_mprintf("ALTER TABLE main.\"%w\" ADD COLUMN \"%w\" %s", table, column,
                               definition);
    if (!sql)
        return SQLITE_NOMEM;
    rc = migration_exec(db, sql);
    sqlite3_free(sql);
    return rc;
}

/* The two baselines must be ordinary rowid tables with the inherited keys and
 * data columns, even when later versions will rebuild or backfill them. */
static int baseline(sqlite3 *db) {
    const char *sql =
        "WITH required(t,n,def,nn,pk) AS (VALUES"
        "('sessions','id','TEXT',0,1),('sessions','name','TEXT',0,0),"
        "('sessions','summary','TEXT',0,0),('sessions','provider','TEXT',1,0),"
        "('sessions','model','TEXT',1,0),('sessions','cwd','TEXT',0,0),"
        "('sessions','created_at','TIMESTAMP',1,0),('sessions','updated_at','TIMESTAMP',1,0),"
        "('sessions','archived','BOOLEAN',0,0),('sessions','parent_id','TEXT',0,0),"
        "('messages','id','INTEGER',0,1),('messages','session_id','TEXT',1,0),"
        "('messages','role','TEXT',1,0),('messages','parts','TEXT',1,0),"
        "('messages','text_content','TEXT',0,0),('messages','duration_ms','INTEGER',0,0),"
        "('messages','created_at','TIMESTAMP',1,0),('messages','sequence','INTEGER',1,0)) "
        "SELECT (SELECT count(*) FROM pragma_table_list WHERE [schema]='main' AND type='table' "
        "AND wr=0 AND strict=0 AND name IN ('sessions','messages'))=2 "
        "AND NOT EXISTS(SELECT * FROM required EXCEPT "
        "SELECT t.name,c.name,upper(c.type),c.[notnull],c.pk FROM pragma_table_list t "
        "JOIN pragma_table_xinfo(t.name,'main') c WHERE t.[schema]='main' "
        "AND t.name IN ('sessions','messages') AND c.hidden=0) "
        "AND (SELECT count(*) FROM pragma_foreign_key_list('sessions','main') "
        "WHERE [from]='parent_id' AND [table]='sessions' AND [to]='id' "
        "AND on_update='NO ACTION' AND on_delete='NO ACTION')=1 "
        "AND (SELECT count(*) FROM pragma_foreign_key_list('messages','main') "
        "WHERE [from]='session_id' AND [table]='sessions' AND [to]='id' "
        "AND on_update='NO ACTION' AND on_delete='CASCADE')=1";
    return db_num(db, sql) == 1 ? SQLITE_OK : SQLITE_SCHEMA;
}

/* Compare compiled-in DDL with the stored SQL, ignoring case in bare tokens
 * and layout only. In particular, whitespace and case inside string literals
 * (FTS config, log event names, visibility prefixes) are significant. */
static int sql_space(unsigned char ch) {
    return ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' || ch == '\f';
}

static int sql_word(unsigned char ch) {
    return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
           (ch >= '0' && ch <= '9') || ch == '_' || ch == '$' || ch >= 128;
}

static size_t token(const char *text) {
    const char *end = text + 1;
    if (*text == '\'' || *text == '"') {
        while (*end) {
            if (*end++ == *text) {
                if (*end != *text)
                    break;
                ++end;
            }
        }
    } else if (sql_word(*text)) {
        while (sql_word(*end))
            ++end;
    }
    return end - text;
}

static int sql_equal(const char *left, const char *right) {
    if (!left || !right)
        return 0;
    for (;;) {
        while (sql_space(*left))
            ++left;
        while (sql_space(*right))
            ++right;
        if (!*left || !*right)
            return *left == *right;
        size_t n = token(left);
        if (n != token(right) || (*left == '\'' ? memcmp(left, right, n)
                                                 : sqlite3_strnicmp(left, right, (int)n)))
            return 0;
        left += n;
        right += n;
    }
}

/* Only the real external-content FTS5 definition is accepted. Compare the
 * SQL before any historical trigger can run against it. */
static int fts_shape(sqlite3 *db, int required) {
    const char *ddl = "CREATE VIRTUAL TABLE messages_fts USING fts5("
                      "text_content,content='messages',content_rowid='id')";
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, "SELECT sql FROM main.sqlite_schema WHERE "
                                    "name='messages_fts' AND type='table'", -1, &q, NULL);
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_ROW)
            rc = sql_equal((const char *)sqlite3_column_text(q, 0), ddl) ? SQLITE_OK : SQLITE_SCHEMA;
        else if (rc == SQLITE_DONE)
            rc = required ? SQLITE_SCHEMA : SQLITE_OK;
    }
    int end = sqlite3_finalize(q);
    return rc ? rc : end;
}

/* Incoming triggers can execute during data backfills, including triggers
 * later replaced by a migration. Compare against the canonical definitions,
 * with only the pinned historical FTS, count and ordering variants allowed.
 * The reference databases contain schema only, never user content. */
static int trigger_shape(sqlite3 *db, int version) {
    const char *stored = "SELECT name,sql FROM main.sqlite_schema WHERE type='trigger'";
    const char *by_name = "SELECT sql FROM main.sqlite_schema WHERE type='trigger' AND name=?1";
    const char *old_fts =
        "CREATE TRIGGER messages_au AFTER UPDATE ON messages BEGIN "
        "INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES('delete',old.id,old.text_content);"
        "INSERT INTO messages_fts(rowid,text_content) VALUES(new.id,new.text_content); END";
    sqlite3 *fresh = NULL, *legacy = NULL;
    sqlite3_stmt *incoming = NULL, *current = NULL, *old = NULL;
    int rc = SQLITE_SCHEMA;
    // db_shape ignores FTS shadow tables. Never exempt unrelated user tables
    // that merely share the reserved prefix, even if v17/v22 will rebuild FTS.
    if (db_num(db, "SELECT count(*) FROM main.sqlite_schema WHERE type='view'") != 0 ||
        db_num(db, "SELECT count(*) FROM pragma_table_list WHERE [schema]='main' AND "
                    "((type='virtual' AND name<>'messages_fts') OR "
                    "(name GLOB 'messages_fts_*' AND type<>'shadow'))") != 0 ||
        sqlite3_open(":memory:", &fresh) || db_fresh(fresh, "sessions") ||
        sqlite3_prepare_v2(db, stored, -1, &incoming, NULL) ||
        sqlite3_prepare_v2(fresh, by_name, -1, &current, NULL))
        goto done;
    if (version < 61) {
        if (sqlite3_open(":memory:", &legacy) || db_fresh(legacy, "sessions") ||
            migration_exec(legacy, "DROP TRIGGER session_change_log_session_metadata;"
                             "DROP TRIGGER session_change_log_project_update") ||
            session_schema_change_log_v52(legacy) || (version <= 26 && session_migrate_messages(legacy, 26)) ||
            sqlite3_prepare_v2(legacy, by_name, -1, &old, NULL))
            goto done;
    }
    int state;
    while ((state = sqlite3_step(incoming)) == SQLITE_ROW) {
        const char *name = (const char *)sqlite3_column_text(incoming, 0);
        const char *ddl = (const char *)sqlite3_column_text(incoming, 1);
        if (!name || !ddl || sqlite3_bind_text(current, 1, name, -1, SQLITE_TRANSIENT))
            goto done;
        int match = sqlite3_step(current) == SQLITE_ROW &&
                    sql_equal(ddl, (const char *)sqlite3_column_text(current, 0));
        if (sqlite3_reset(current))
            goto done;
        if (!match && version < 32 && !strcmp(name, "messages_au"))
            match = sql_equal(ddl, old_fts);
        if (!match && old && (version < 60 || !strcmp(name, "session_change_log_project_update"))) {
            if (sqlite3_bind_text(old, 1, name, -1, SQLITE_TRANSIENT))
                goto done;
            match = sqlite3_step(old) == SQLITE_ROW &&
                    sql_equal(ddl, (const char *)sqlite3_column_text(old, 0));
            if (sqlite3_reset(old))
                goto done;
        }
        if (!match)
            goto done;
    }
    rc = state == SQLITE_DONE ? SQLITE_OK : state;
done:
    sqlite3_finalize(old);
    sqlite3_finalize(current);
    sqlite3_finalize(incoming);
    if (legacy)
        sqlite3_close(legacy);
    if (fresh)
        sqlite3_close(fresh);
    return rc;
}

static int marker(sqlite3 *db, int *version) {
    int modern = 0;
    int marker_exists;
    int rc = migration_has_table(db, "schema_version", &marker_exists);
    if (rc)
        return rc;
    *version = 0;
    if (!marker_exists)
        return migration_exec(db, "CREATE TABLE schema_version(version INTEGER NOT NULL);"
                            "INSERT INTO schema_version VALUES(0)");

    const char *legacy = "CREATE TABLE schema_version(version INTEGER NOT NULL)";
    const char *canonical = "CREATE TABLE schema_version (id INTEGER PRIMARY KEY CHECK (id = 1),"
                            "version INTEGER NOT NULL)";
    const char *renamed = "CREATE TABLE \"schema_version\" (id INTEGER PRIMARY KEY CHECK (id = 1),"
                          "version INTEGER NOT NULL)";
    sqlite3_stmt *q = NULL;
    rc = sqlite3_prepare_v2(db, "SELECT sql FROM main.sqlite_schema WHERE "
                                "name='schema_version' AND type='table'", -1, &q, NULL);
    if (!rc) {
        rc = SQLITE_SCHEMA;
        if (sqlite3_step(q) == SQLITE_ROW) {
            const char *ddl = (const char *)sqlite3_column_text(q, 0);
            modern = sql_equal(ddl, canonical) || sql_equal(ddl, renamed);
            if (modern || sql_equal(ddl, legacy))
                rc = SQLITE_OK;
        }
    }
    int end = sqlite3_finalize(q);
    if (rc || end)
        return rc ? rc : end;
    if (db_num(db, "SELECT count(*) FROM main.sqlite_schema WHERE tbl_name='schema_version' "
                    "AND type<>'table'") != 0 ||
        (modern && db_num(db, "SELECT id FROM main.schema_version") != 1))
        return SQLITE_SCHEMA;
    /* Empty legacy and repeated identical legacy markers are known Go
     * histories. Conflicting, non-integer, negative or future markers fail. */
    *version = db_num(db, "SELECT CASE WHEN count(*)=0 THEN 0 WHEN min(version)=max(version) "
                           "AND sum(typeof(version)<>'integer')=0 THEN min(version) END "
                           "FROM main.schema_version");
    if (*version < 0 || *version > 87 || (*version >= 49 && !modern))
        return SQLITE_SCHEMA;
    int rows = db_num(db, "SELECT count(*) FROM main.schema_version");
    if (rows < 0)
        return SQLITE_SCHEMA;
    return rows ? SQLITE_OK : migration_exec(db, "INSERT INTO main.schema_version VALUES(0)");
}

static int stamp(sqlite3 *db, int version, int normalize) {
    char *sql = sqlite3_mprintf(
        normalize ? "CREATE TABLE main.schema_version_new (id INTEGER PRIMARY KEY CHECK (id = 1),"
                    "version INTEGER NOT NULL);"
                    "INSERT INTO main.schema_version_new VALUES(1,%d);DROP TABLE main.schema_version;"
                    "ALTER TABLE main.schema_version_new RENAME TO schema_version"
                  : "UPDATE main.schema_version SET version=%d",
        version);
    if (!sql)
        return SQLITE_NOMEM;
    int rc = migration_exec(db, sql);
    sqlite3_free(sql);
    return rc;
}

int session_migrate(sqlite3 *db) {
    static const struct {
        int through;
        int (*fn)(sqlite3 *, int);
    } ranges[] = {{16, session_migrate_settings}, {29, session_migrate_messages}, {41, session_migrate_history}, {52, session_migrate_sync},
                  {63, session_migrate_activity}, {72, session_migrate_notifications}, {79, session_migrate_search}, {87, session_migrate_usage}};
    if (!sqlite3_get_autocommit(db) || db_num(db, "PRAGMA main.application_id") != 0 ||
        db_num(db, "PRAGMA main.user_version") != 0)
        return SQLITE_SCHEMA;
    int rc = migration_exec(db, "PRAGMA foreign_keys=OFF;BEGIN IMMEDIATE");
    if (rc)
        return rc;

    int version;
    if ((rc = baseline(db)) || (rc = fts_shape(db, 0)) || (rc = marker(db, &version)) ||
        (rc = trigger_shape(db, version)))
        goto fail;
    size_t range = 0;
    for (int step = version + 1; step <= ranges[sizeof ranges / sizeof *ranges - 1].through; step++) {
        while (step > ranges[range].through)
            range++;
        if ((rc = ranges[range].fn(db, step)) || (rc = stamp(db, step, step == 49)))
            goto fail;
    }
    if ((rc = fts_shape(db, 1)) ||
        (rc = migration_exec(db, "INSERT INTO main.messages_fts(messages_fts,rank) VALUES('integrity-check',1)")) ||
        (rc = migration_exec(db, "COMMIT")))
        goto fail;
    return SQLITE_OK;
fail:
    if (!sqlite3_get_autocommit(db))
        migration_exec(db, "ROLLBACK");
    return rc;
}
