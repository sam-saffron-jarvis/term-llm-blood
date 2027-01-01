#include "internal/session/migrate/session_migrate.h"

// Both role migrations precede turn_index and all other message extensions.
// Refuse an unexpected shape rather than silently dropping columns or objects.
static int check_rebuild_shape(sqlite3 *db) {
    static const char sql[] =
        "WITH expected(name,type,nn,pk) AS (VALUES"
        "('id','INTEGER',0,1),('session_id','TEXT',1,0),('role','TEXT',1,0),"
        "('parts','TEXT',1,0),('text_content','TEXT',0,0),('duration_ms','INTEGER',0,0),"
        "('created_at','TIMESTAMP',1,0),('sequence','INTEGER',1,0))"
        " SELECT (SELECT count(*) FROM pragma_table_xinfo('messages','main'))=8"
        " AND NOT EXISTS(SELECT name,upper(type),[notnull],pk FROM"
        " pragma_table_xinfo('messages','main') WHERE hidden=0 EXCEPT SELECT * FROM expected)"
        " AND NOT EXISTS(SELECT * FROM expected EXCEPT SELECT name,upper(type),[notnull],pk"
        " FROM pragma_table_xinfo('messages','main') WHERE hidden=0)"
        " AND NOT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE tbl_name='messages' AND NOT ("
        " (type='table' AND name='messages') OR (type='index' AND name IN"
        " ('idx_messages_session_id','idx_messages_session_sequence','idx_messages_session_role')) OR"
        " (type='trigger' AND name IN ('messages_ai','messages_ad','messages_au'))))"
        " AND (SELECT count(*) FROM pragma_foreign_key_list('messages','main'))=1"
        " AND EXISTS(SELECT 1 FROM pragma_foreign_key_list('messages','main') WHERE"
        " [table]='sessions' AND [from]='session_id' AND [to]='id' AND on_delete='CASCADE'"
        " AND on_update='NO ACTION')"
        " AND NOT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE name='messages_fts'"
        " AND (type!='table' OR coalesce(lower(sql),'') NOT GLOB 'create virtual table*using*fts5*(*'))";
    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc == SQLITE_OK) {
        rc = sqlite3_step(stmt);
        if (rc == SQLITE_ROW)
            rc = sqlite3_column_int(stmt, 0) == 1 ? SQLITE_OK : SQLITE_SCHEMA;
    }
    int finish = sqlite3_finalize(stmt);
    return rc == SQLITE_OK ? finish : rc;
}

#define SESSION_SCHEMA_ROLE_INDEX \
    "CREATE INDEX IF NOT EXISTS idx_messages_session_role ON messages(session_id,role);"

static int rebuild_messages(sqlite3 *db, int step) {
    static const char create[] =
        "CREATE TABLE messages_rebuild ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
        "role TEXT NOT NULL CHECK (role IN ('user','assistant','system','tool','developer'%s)),"
        "parts TEXT NOT NULL,text_content TEXT,duration_ms INTEGER,"
        "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,sequence INTEGER NOT NULL);";
    static const char copy[] =
        "INSERT INTO messages_rebuild(id,session_id,role,parts,text_content,duration_ms,created_at,sequence)"
        " SELECT id,session_id,role,parts,text_content,duration_ms,created_at,sequence FROM messages;"
        "DROP TABLE messages;DROP TABLE IF EXISTS messages_fts;"
        "ALTER TABLE messages_rebuild RENAME TO messages;"
        "CREATE INDEX idx_messages_session_id ON messages(session_id,sequence);"
        "CREATE UNIQUE INDEX idx_messages_session_sequence ON messages(session_id,sequence);"
        SESSION_SCHEMA_ROLE_INDEX
        "CREATE VIRTUAL TABLE messages_fts USING fts5(text_content,content='messages',content_rowid='id');"
        "INSERT INTO messages_fts(rowid,text_content) SELECT id,text_content FROM messages;"
        "CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN"
        " INSERT INTO messages_fts(rowid,text_content) VALUES (new.id,new.text_content); END;"
        "CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN"
        " INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES ('delete',old.id,old.text_content); END;"
        "CREATE TRIGGER messages_au AFTER UPDATE ON messages BEGIN"
        " INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES ('delete',old.id,old.text_content);"
        " INSERT INTO messages_fts(rowid,text_content) VALUES (new.id,new.text_content); END;";
    int rc = check_rebuild_shape(db);
    if (rc != SQLITE_OK)
        return rc;
    char *ddl = sqlite3_mprintf(create, step == 22 ? ",'event'" : "");
    if (!ddl)
        return SQLITE_NOMEM;
    rc = migration_exec(db, ddl);
    sqlite3_free(ddl);
    return rc == SQLITE_OK ? migration_exec(db, copy) : rc;
}

#define SESSION_SCHEMA_TRIM_TEXT(row) \
    "TRIM(COALESCE(" row ".text_content,''),char(9)||char(10)||char(11)||char(12)||char(13)||char(32))"
#define SESSION_SCHEMA_VISIBLE(row) \
    "((" row ".role='user' AND substr(" SESSION_SCHEMA_TRIM_TEXT(row) ",1,20)<>'[Context Compaction]') OR (" \
    row ".role='assistant' AND " SESSION_SCHEMA_TRIM_TEXT(row) "<>''))"
#define SESSION_SCHEMA_NO_TAIL(row) "COALESCE(" row ".compaction_tail,FALSE)=FALSE"
#define SESSION_SCHEMA_VISIBLE_V27(row) "(" SESSION_SCHEMA_NO_TAIL(row) " AND " SESSION_SCHEMA_VISIBLE(row) ")"
#define SESSION_SCHEMA_VISIBLE_V26(row) "(" SESSION_SCHEMA_NO_TAIL(row) " AND " row ".role IN ('user','assistant'))"

#define SESSION_SCHEMA_RECOUNT(pred) \
    "UPDATE sessions SET message_count=COALESCE((SELECT COUNT(*) FROM messages m" \
    " WHERE m.session_id=sessions.id AND " pred "),0);"

#define SESSION_SCHEMA_COUNT_TRIGGERS(old_countable, new_countable) \
    "DROP TRIGGER IF EXISTS messages_count_ai;DROP TRIGGER IF EXISTS messages_count_ad;" \
    "DROP TRIGGER IF EXISTS messages_count_au;" \
    "CREATE TRIGGER messages_count_ai AFTER INSERT ON messages WHEN " new_countable " BEGIN" \
    " UPDATE sessions SET message_count=COALESCE(message_count,0)+1 WHERE id=new.session_id; END;" \
    "CREATE TRIGGER messages_count_ad AFTER DELETE ON messages WHEN " old_countable " BEGIN" \
    " UPDATE sessions SET message_count=COALESCE(message_count,0)-1 WHERE id=old.session_id; END;" \
    "CREATE TRIGGER messages_count_au AFTER UPDATE ON messages" \
    " WHEN old.session_id<>new.session_id OR (" old_countable "<>" new_countable ") BEGIN" \
    " UPDATE sessions SET message_count=COALESCE(message_count,0)-CASE WHEN " old_countable \
    " THEN 1 ELSE 0 END WHERE id=old.session_id;" \
    " UPDATE sessions SET message_count=COALESCE(message_count,0)+CASE WHEN " new_countable \
    " THEN 1 ELSE 0 END WHERE id=new.session_id; END;"

// v49 also reinstalls the v27 triggers and recomputes counts.
int session_schema_message_count_v27(sqlite3 *db) {
    return migration_exec(db, SESSION_SCHEMA_COUNT_TRIGGERS(SESSION_SCHEMA_VISIBLE_V27("old"), SESSION_SCHEMA_VISIBLE_V27("new"))
                            SESSION_SCHEMA_RECOUNT(SESSION_SCHEMA_VISIBLE_V27("m")));
}

int session_migrate_messages(sqlite3 *db, int step) {
    int rc;
    switch (step) {
    case 17:
    case 22:
        return rebuild_messages(db, step);
    case 18:
        rc = migration_add_column(db, "sessions", "last_total_tokens", "INTEGER DEFAULT 0");
        return rc == SQLITE_OK ? migration_add_column(db, "sessions", "last_message_count", "INTEGER DEFAULT 0") : rc;
    case 19:
        return migration_add_column(db, "sessions", "reasoning_effort", "TEXT");
    case 20:
        rc = migration_add_column(db, "sessions", "last_message_at", "TIMESTAMP");
        if (rc != SQLITE_OK)
            return rc;
        return migration_exec(db,
                        "UPDATE sessions SET last_message_at=(SELECT MAX(m.created_at) FROM messages m"
                        " WHERE m.session_id=sessions.id AND m.role IN ('user','assistant'))"
                        " WHERE EXISTS(SELECT 1 FROM messages m WHERE m.session_id=sessions.id"
                        " AND m.role IN ('user','assistant'));"
                        "CREATE INDEX IF NOT EXISTS idx_sessions_last_message ON sessions(last_message_at DESC);");
    case 21:
        return migration_exec(db, SESSION_SCHEMA_ROLE_INDEX);
    case 23:
        return migration_add_column(db, "sessions", "compaction_count", "INTEGER DEFAULT 0");
    case 24:
        return migration_add_column(db, "messages", "turn_index", "INTEGER DEFAULT 0");
    case 25:
        rc = migration_add_column(db, "sessions", "message_count", "INTEGER DEFAULT 0");
        return rc == SQLITE_OK ? migration_exec(db, SESSION_SCHEMA_RECOUNT(SESSION_SCHEMA_VISIBLE("m"))) : rc;
    case 26:
        rc = migration_add_column(db, "messages", "compaction_tail", "BOOLEAN DEFAULT FALSE");
        if (rc != SQLITE_OK)
            return rc;
        // The pinned v26 writes used a role-only trigger; its initial recount used
        // the newer text predicate. v27 intentionally realigns both.
        return migration_exec(db, SESSION_SCHEMA_COUNT_TRIGGERS(SESSION_SCHEMA_VISIBLE_V26("old"), SESSION_SCHEMA_VISIBLE_V26("new"))
                                SESSION_SCHEMA_RECOUNT(SESSION_SCHEMA_VISIBLE_V27("m")));
    case 27:
        return session_schema_message_count_v27(db);
    case 28:
        return migration_exec(db, "CREATE INDEX IF NOT EXISTS idx_messages_role_id ON messages(role,id);");
    case 29:
        return migration_exec(db, "CREATE INDEX IF NOT EXISTS idx_messages_role_created_id ON messages(role,created_at,id);");
    default:
        return SQLITE_MISUSE;
    }
}
