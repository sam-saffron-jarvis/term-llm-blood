#include "internal/session/migrate/session_migrate.h"

// Pinned Go v86 rebuilds the usage primary key and only announces changes
// after copying the old rows. A pre-release store can already carry any of
// these four columns; preserve the ones it has, and otherwise use defaults.
static int usage_v86(sqlite3 *db) {
    static const char *const optional[] = {"provider", "price_model", "billing", "reported_cost_usd"};
    const char *parts[] = {"", "", "", ""};
    int count = 14;
    for (int i = 0; i < 4; ++i) {
        int exists, rc = migration_has_column(db, "session_model_usage", optional[i], &exists);
        if (rc != SQLITE_OK)
            return rc;
        if (exists) {
            parts[i] = optional[i];
            ++count;
        }
    }

    // The projection below requires every old counter. Also reject extra or
    // hidden columns: a rebuild would otherwise discard unknown state.
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, "SELECT count(*) FROM pragma_table_xinfo('session_model_usage',"
                                    "'main') HAVING max(hidden)=0", -1, &q, NULL);
    if (rc != SQLITE_OK)
        return rc;
    int match = sqlite3_step(q) == SQLITE_ROW && sqlite3_column_int(q, 0) == count;
    rc = sqlite3_finalize(q);
    if (rc != SQLITE_OK || !match)
        return rc != SQLITE_OK ? rc : SQLITE_SCHEMA;

    char *columns = sqlite3_mprintf(
        "session_id,model,kind,input_tokens,output_tokens,cached_input_tokens,cache_write_tokens,"
        "cache_write_1h_tokens,web_search_requests,llm_turns,tool_calls,llm_ms,tool_ms,updated_at"
        "%s%s%s%s%s%s%s%s",
        *parts[0] ? "," : "", parts[0], *parts[1] ? "," : "", parts[1],
        *parts[2] ? "," : "", parts[2], *parts[3] ? "," : "", parts[3]);
    if (!columns)
        return SQLITE_NOMEM;
    char *sql = sqlite3_mprintf(
        "CREATE TABLE session_model_usage_v85 AS SELECT %s FROM session_model_usage;"
        "DROP TABLE session_model_usage;"
        "CREATE TABLE session_model_usage ("
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
        "model TEXT NOT NULL,kind TEXT NOT NULL,provider TEXT NOT NULL DEFAULT '',"
        "price_model TEXT NOT NULL DEFAULT '',billing TEXT NOT NULL DEFAULT '',"
        "reported_cost_usd REAL NOT NULL DEFAULT 0,input_tokens INTEGER NOT NULL DEFAULT 0,"
        "output_tokens INTEGER NOT NULL DEFAULT 0,cached_input_tokens INTEGER NOT NULL DEFAULT 0,"
        "cache_write_tokens INTEGER NOT NULL DEFAULT 0,cache_write_1h_tokens INTEGER NOT NULL DEFAULT 0,"
        "web_search_requests INTEGER NOT NULL DEFAULT 0,llm_turns INTEGER NOT NULL DEFAULT 0,"
        "tool_calls INTEGER NOT NULL DEFAULT 0,llm_ms INTEGER NOT NULL DEFAULT 0,"
        "tool_ms INTEGER NOT NULL DEFAULT 0,updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        "PRIMARY KEY(session_id,model,kind,provider,price_model,billing));"
        "INSERT INTO session_model_usage (%s) SELECT %s FROM session_model_usage_v85;"
        "DROP TABLE session_model_usage_v85;"
        "CREATE TRIGGER session_change_log_usage_insert AFTER INSERT ON session_model_usage BEGIN "
        "INSERT INTO session_change_log(kind, session_id) VALUES ('session.usage_changed', NEW.session_id);"
        "END;"
        "CREATE TRIGGER session_change_log_usage_update AFTER UPDATE ON session_model_usage BEGIN "
        "INSERT INTO session_change_log(kind, session_id) VALUES ('session.usage_changed', NEW.session_id);"
        "END;"
        "CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_id) WHERE parent_id IS NOT NULL;",
        columns, columns, columns);
    sqlite3_free(columns);
    if (!sql)
        return SQLITE_NOMEM;
    rc = migration_exec(db, sql);
    sqlite3_free(sql);
    return rc;
}

int session_migrate_usage(sqlite3 *db, int step) {
    int rc;
    switch (step) {
    case 80:
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_agent_watches ("
            "watch_id TEXT PRIMARY KEY,parent_session_id TEXT NOT NULL,"
            "parent_response_id TEXT NOT NULL DEFAULT '',mode TEXT NOT NULL,"
            "fail_fast INTEGER NOT NULL DEFAULT 0,note TEXT NOT NULL DEFAULT '',"
            "state TEXT NOT NULL DEFAULT 'pending',owner_instance_id TEXT NOT NULL DEFAULT '',"
            "wake_suppressed INTEGER NOT NULL DEFAULT 0,created_at DATETIME NOT NULL,"
            "updated_at DATETIME NOT NULL,notified_at DATETIME);"
            "CREATE INDEX IF NOT EXISTS idx_session_agent_watches_parent "
            "ON session_agent_watches(parent_session_id,state,updated_at);"
            "CREATE TABLE IF NOT EXISTS session_agent_watch_targets ("
            "watch_id TEXT NOT NULL REFERENCES session_agent_watches(watch_id) ON DELETE CASCADE,"
            "position INTEGER NOT NULL,child_session_id TEXT NOT NULL,run_generation INTEGER NOT NULL,"
            "PRIMARY KEY(watch_id,child_session_id));"
            "CREATE INDEX IF NOT EXISTS idx_session_agent_watch_targets_child "
            "ON session_agent_watch_targets(child_session_id,run_generation);");
    case 81:
        // No FK: unbound branch exclusions and reservations outlive a child.
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_agent_handles ("
            "parent_session_id TEXT NOT NULL,handle TEXT NOT NULL,child_session_id TEXT UNIQUE,"
            "PRIMARY KEY(parent_session_id,handle));");
    case 82:
        // Neither compact ID table backfills IDs for old runs or turns.
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_code_cells ("
            "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,cell_id TEXT NOT NULL,"
            "PRIMARY KEY(session_id,cell_id));");
    case 83:
        rc = migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_prompt_cache ("
            "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
            "mode TEXT NOT NULL DEFAULT '',paused INTEGER NOT NULL DEFAULT 0,"
            "last_request_ms INTEGER NOT NULL DEFAULT 0);");
        if (rc != SQLITE_OK)
            return rc;
        return migration_add_column(db, "session_model_usage", "cache_write_1h_tokens",
                              "INTEGER NOT NULL DEFAULT 0");
    case 84:
        return migration_add_column(db, "session_model_usage", "web_search_requests",
                              "INTEGER NOT NULL DEFAULT 0");
    case 85:
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_prompt_window ("
            "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
            "state TEXT NOT NULL CHECK (state IN ('pinned', 'invalidated')),"
            "prompt TEXT NOT NULL DEFAULT '',agent TEXT NOT NULL DEFAULT '',"
            "runtime_dir TEXT NOT NULL DEFAULT '');");
    case 86:
        return usage_v86(db);
    case 87:
        // Keep the prior offline native v86→87 path strict about collisions.
        return migration_exec(db,
            "CREATE TABLE session_spill_counters ("
            "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
            "last_reserved INTEGER NOT NULL DEFAULT 0 CHECK (last_reserved >= 0));");
    default:
        return SQLITE_MISUSE;
    }
}
