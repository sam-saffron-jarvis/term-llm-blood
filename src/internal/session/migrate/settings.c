#include "internal/session/migrate/session_migrate.h"

struct session_column {
    const char *name;
    const char *definition;
};

static int session_columns(sqlite3 *db, const struct session_column *columns) {
    for (; columns->name; columns++) {
        int rc = migration_add_column(db, "sessions", columns->name, columns->definition);
        if (rc != SQLITE_OK)
            return rc;
    }
    return SQLITE_OK;
}

static int session_column_then(sqlite3 *db, const char *column, const char *definition,
                               const char *sql) {
    int rc = migration_add_column(db, "sessions", column, definition);
    return rc == SQLITE_OK ? migration_exec(db, sql) : rc;
}

static int repair_message_sequences(sqlite3 *db) {
    // Rank the whole session when any pair collides, including messages whose
    // old sequence was unique. Materialize the ranks before updating messages.
    return migration_exec(db,
        "WITH affected AS ("
        " SELECT DISTINCT session_id FROM messages GROUP BY session_id,sequence HAVING count(*)>1"
        "), ranked AS MATERIALIZED ("
        " SELECT m.id,row_number() OVER (PARTITION BY m.session_id ORDER BY m.created_at,m.id)-1 AS seq"
        " FROM affected a JOIN messages m ON m.session_id=a.session_id"
        ") UPDATE messages SET sequence=r.seq FROM ranked r WHERE messages.id=r.id;"
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_sequence ON messages(session_id,sequence);"
        "CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status)");
}

int session_migrate_settings(sqlite3 *db, int step) {
    static const struct session_column settings[] = {
        {"search", "BOOLEAN DEFAULT FALSE"},
        {"tools", "TEXT"},
        {"mcp", "TEXT"},
        {0, 0},
    };
    static const struct session_column metrics[] = {
        {"user_turns", "INTEGER DEFAULT 0"},
        {"llm_turns", "INTEGER DEFAULT 0"},
        {"tool_calls", "INTEGER DEFAULT 0"},
        {"input_tokens", "INTEGER DEFAULT 0"},
        {"output_tokens", "INTEGER DEFAULT 0"},
        {"status", "TEXT DEFAULT 'active'"},
        {"tags", "TEXT"},
        {0, 0},
    };
    static const struct session_column titles[] = {
        {"generated_short_title", "TEXT"},
        {"generated_long_title", "TEXT"},
        {"title_source", "TEXT"},
        {"title_generated_at", "TIMESTAMP"},
        {"title_basis_msg_seq", "INTEGER DEFAULT 0"},
        {0, 0},
    };
    switch (step) {
    case 1:
        return session_columns(db, settings);
    case 2:
        return session_columns(db, metrics);
    case 3:
        return repair_message_sequences(db);
    case 4:
        return session_column_then(db, "mode", "TEXT DEFAULT 'chat'",
            "CREATE INDEX IF NOT EXISTS idx_sessions_mode ON sessions(mode)");
    case 5:
        return migration_add_column(db, "sessions", "agent", "TEXT");
    case 6:
        // Go orders by creation time in historical table-scan order. Break
        // ties explicitly by rowid so a query plan change cannot renumber them.
        return session_column_then(db, "number", "INTEGER",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_number ON sessions(number);"
            "WITH numbered AS (SELECT id,row_number() OVER (ORDER BY created_at,rowid) AS num FROM sessions)"
            " UPDATE sessions SET number=(SELECT num FROM numbered WHERE numbered.id=sessions.id)");
    case 7:
        return migration_add_column(db, "sessions", "cached_input_tokens", "INTEGER DEFAULT 0");
    case 8:
        return migration_add_column(db, "sessions", "provider_key", "TEXT");
    case 9:
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS push_subscriptions ("
            " id TEXT PRIMARY KEY,endpoint TEXT NOT NULL UNIQUE,key_p256dh TEXT NOT NULL,"
            " key_auth TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT (datetime('now')),last_used_at TEXT"
            ")");
    case 10:
        return migration_add_column(db, "sessions", "compaction_seq", "INTEGER DEFAULT -1");
    case 11:
        return migration_add_column(db, "sessions", "cache_write_tokens", "INTEGER DEFAULT 0");
    case 12:
        return session_columns(db, titles);
    case 13:
        return session_column_then(db, "origin", "TEXT DEFAULT 'tui'",
            "UPDATE sessions SET origin='tui' WHERE origin IS NULL OR trim(origin)='';"
            "CREATE INDEX IF NOT EXISTS idx_sessions_origin ON sessions(origin)");
    case 14:
        return session_column_then(db, "pinned", "BOOLEAN DEFAULT FALSE",
            "UPDATE sessions SET pinned=FALSE WHERE pinned IS NULL;"
            "CREATE INDEX IF NOT EXISTS idx_sessions_pinned ON sessions(pinned)");
    case 15:
        return session_column_then(db, "title_skipped_at", "TIMESTAMP",
            "CREATE INDEX IF NOT EXISTS idx_sessions_title_skipped "
            "ON sessions(archived,title_skipped_at,updated_at DESC)");
    case 16:
        return session_column_then(db, "last_user_message_at", "TIMESTAMP",
            "UPDATE sessions SET last_user_message_at=(SELECT max(m.created_at) FROM messages m"
            " WHERE m.session_id=sessions.id AND m.role='user')"
            " WHERE EXISTS (SELECT 1 FROM messages m WHERE m.session_id=sessions.id AND m.role='user');"
            "CREATE INDEX IF NOT EXISTS idx_sessions_last_user_msg ON sessions(last_user_message_at DESC)");
    default:
        return SQLITE_MISUSE;
    }
}
