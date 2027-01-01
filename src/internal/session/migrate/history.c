#include "internal/session/migrate/session_migrate.h"

// v38 was reserved after shipping a now-retired persistent side-session design.
static int retire_side_sessions(sqlite3 *db) {
    int has_kind = 0, has_root = 0;
    int rc = migration_has_column(db, "sessions", "kind", &has_kind);
    if (rc != SQLITE_OK)
        return rc;
    // Only the retired overlay owned side_context_messages. Do not discard an
    // unrelated table with that name on ordinary histories.
    if (!has_kind) {
        int has_context;
        rc = migration_has_table(db, "side_context_messages", &has_context);
        if (rc || has_context)
            return rc ? rc : SQLITE_SCHEMA;
    }
    if (has_kind) {
        rc = migration_has_column(db, "sessions", "root_id", &has_root);
        if (rc != SQLITE_OK)
            return rc;
        rc = migration_exec(db, "UPDATE sessions SET parent_id = NULL WHERE parent_id IN "
                          "(SELECT id FROM sessions WHERE kind = 'side')");
        if (rc != SQLITE_OK)
            return rc;
        if (has_root) {
            rc = migration_exec(db, "UPDATE sessions SET root_id = NULL WHERE root_id IN "
                              "(SELECT id FROM sessions WHERE kind = 'side') AND kind <> 'side'");
            if (rc != SQLITE_OK)
                return rc;
        }
        // Match the pinned store's ON DELETE CASCADE with foreign_keys off in our
        // migration transaction. Deleting the messages also runs their FTS trigger.
        rc = migration_exec(db, "DELETE FROM messages WHERE session_id IN "
                          "(SELECT id FROM sessions WHERE kind = 'side');"
                          "DELETE FROM session_provider_state WHERE session_id IN "
                          "(SELECT id FROM sessions WHERE kind = 'side');"
                          "DELETE FROM sessions WHERE kind = 'side';");
        if (rc != SQLITE_OK)
            return rc;
    }
    return migration_exec(db, "DROP TABLE IF EXISTS side_context_messages;"
                         "DROP INDEX IF EXISTS idx_sessions_one_open_side;"
                         "DROP INDEX IF EXISTS idx_sessions_root_kind;");
}

int session_migrate_history(sqlite3 *db, int step) {
    switch (step) {
    case 30:
        return migration_exec(db, "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_activity ON "
                             "sessions(archived, COALESCE(pinned, FALSE) DESC, "
                             "COALESCE(last_message_at, last_user_message_at, created_at) DESC);"
                             "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_last_user_activity ON "
                             "sessions(archived, COALESCE(pinned, FALSE) DESC, "
                             "COALESCE(last_user_message_at, created_at) DESC);");
    case 31:
        return migration_exec(db, "CREATE TABLE IF NOT EXISTS session_provider_state ("
                             "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
                             "provider_key TEXT NOT NULL,"
                             "state BLOB NOT NULL,"
                             "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                             "PRIMARY KEY (session_id, provider_key));");
    case 32:
        return migration_exec(db, "DROP TRIGGER IF EXISTS messages_au;"
                             "CREATE TRIGGER messages_au AFTER UPDATE OF text_content ON messages "
                             "BEGIN "
                             "INSERT INTO messages_fts(messages_fts, rowid, text_content) "
                             "VALUES ('delete', old.id, old.text_content);"
                             "INSERT INTO messages_fts(rowid, text_content) "
                             "VALUES (new.id, new.text_content);"
                             "END;");
    case 33:
        return migration_add_column(db, "sessions", "approval_mode", "TEXT");
    case 34:
        return migration_add_column(db, "sessions", "worktree_dir", "TEXT");
    case 35:
        return migration_add_column(db, "sessions", "goal", "TEXT");
    case 36:
        return migration_add_column(db, "sessions", "reasoning_mode", "TEXT");
    case 37:
        return migration_add_column(db, "sessions", "share", "TEXT");
    case 38:
        return SQLITE_OK;
    case 39:
        return retire_side_sessions(db);
    case 40:
        return migration_exec(db, "CREATE TABLE IF NOT EXISTS session_plans ("
                             "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
                             "snapshot TEXT NOT NULL,"
                             "version INTEGER NOT NULL DEFAULT 1,"
                             "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);");
    case 41: {
        int rc = migration_add_column(db, "sessions", "transcript_rev", "INTEGER NOT NULL DEFAULT 0");
        if (rc != SQLITE_OK)
            return rc;
        return migration_exec(db, "UPDATE sessions SET transcript_rev = COALESCE(message_count, 0)");
    }
    default:
        return SQLITE_MISUSE;
    }
}
