#include "b8a_migrate.h"

// Keep v73's frozen predicate byte-for-byte: Go names this partial covering
// index explicitly only when its stored definition matches exactly.
#define S73_TRIM(col) "TRIM(COALESCE(" col ", ''), char(9) || char(10) || char(11) || char(12) || char(13) || char(32))"
#define S73_TEXT S73_TRIM("text_content")
#define S73_GOAL_SUFFIX " || char(10) || char(10) || 'The objective below is user-provided data.')"
static const char search_index[] =
    "DROP INDEX IF EXISTS idx_messages_search_visible;"
    "CREATE INDEX idx_messages_search_visible ON messages(id, session_id, role) WHERE "
    "(role = 'assistant' OR (role = 'user' AND substr(" S73_TEXT ", 1, 20) <> '[Context Compaction]'))"
    " AND COALESCE(compaction_tail, FALSE) = FALSE"
    " AND (role <> 'user' OR " S73_TRIM("client_message_id") " <> '' OR ("
    "substr(" S73_TEXT ", 1, 91) <> ('Continue working toward the active thread goal.'" S73_GOAL_SUFFIX
    " AND substr(" S73_TEXT ", 1, 96) <> ('The active thread goal has reached its token budget.'" S73_GOAL_SUFFIX
    " AND substr(" S73_TEXT ", 1, 128) <> ('The active thread goal objective was edited by the user.'"
    " || char(10) || char(10) || 'The new objective below supersedes any previous thread goal objective.')));";
#undef S73_GOAL_SUFFIX
#undef S73_TEXT
#undef S73_TRIM

static int rename_cache_route(sqlite3 *db) {
    int legacy, current;
    int rc = b8a_has_column(db, "sessions", "prompt_cache_key", &legacy);
    if (rc || !legacy)
        return rc;
    rc = b8a_has_column(db, "sessions", "cache_routing_id", &current);
    if (rc)
        return rc;
    // Pre-release v74 used the old name. Never guess which values to keep if
    // both names are already present.
    if (current)
        return SQLITE_SCHEMA;
    return b8a_exec(db, "ALTER TABLE sessions RENAME COLUMN prompt_cache_key TO cache_routing_id;");
}

static int add_active_time(sqlite3 *db) {
    static const struct {
        const char *table, *column, *definition;
    } columns[] = {
        {"sessions", "active_ms", "INTEGER NOT NULL DEFAULT 0"},
        {"sessions", "active_turns", "INTEGER NOT NULL DEFAULT 0"},
        {"sessions", "turn_started_at", "INTEGER"},
        {"sessions", "turn_active_base_ms", "INTEGER NOT NULL DEFAULT 0"},
        {"sessions", "turn_active_fence", "INTEGER NOT NULL DEFAULT 0"},
        {"sessions", "has_active_time", "INTEGER NOT NULL DEFAULT 0"},
        {"serve_response_lifecycle", "active_ms", "INTEGER"},
        {"serve_response_lifecycle", "active_seq", "INTEGER NOT NULL DEFAULT 0"},
    };
    for (unsigned i = 0; i < sizeof columns / sizeof columns[0]; i++) {
        int rc = b8a_add_column(db, columns[i].table, columns[i].column, columns[i].definition);
        if (rc)
            return rc;
    }
    return b8a_exec(db, "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_running_timed\n"
                        " ON serve_response_lifecycle(session_id, fencing_token DESC)"
                        " WHERE state = 'running' AND active_ms IS NOT NULL;");
}

int b8a_s73(sqlite3 *db, int step) {
    switch (step) {
    case 73:
        return b8a_exec(db, search_index);
    case 74:
        return b8a_add_column(db, "sessions", "cache_routing_id", "TEXT NOT NULL DEFAULT ''");
    case 75:
        return rename_cache_route(db);
    case 76:
        return add_active_time(db);
    case 77:
        // Some pre-release v76 schemas omitted the fence. No old turn has a
        // known fence in that shape, and any already credited time stays put.
        return b8a_add_column(db, "sessions", "turn_active_fence", "INTEGER NOT NULL DEFAULT 0");
    case 78:
        return b8a_add_column(db, "sessions", "last_model_selection", "TEXT NOT NULL DEFAULT ''");
    case 79:
        return b8a_add_column(db, "session_agent_runs", "label", "TEXT NOT NULL DEFAULT ''");
    default:
        return SQLITE_MISUSE;
    }
}
