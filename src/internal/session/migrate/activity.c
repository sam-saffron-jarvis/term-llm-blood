#include "internal/session/migrate/session_migrate.h"
#include <stddef.h>

static int audit_identity_v53(sqlite3 *db) {
    int rc = migration_exec(db, "DROP TRIGGER IF EXISTS session_change_log_session_metadata;");
    return rc == SQLITE_OK ? session_schema_change_log_v52(db) : rc;
}

static int attention_v54(sqlite3 *db) {
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS serve_response_lifecycle ("
        "response_id TEXT PRIMARY KEY,"
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
        "run_epoch INTEGER NOT NULL,"
        "state TEXT NOT NULL CHECK (state IN ('running','completed','failed','cancelled','orphaned')),"
        "owner_instance_id TEXT NOT NULL, fencing_token INTEGER NOT NULL, lease_expires_at INTEGER NOT NULL,"
        "started_rev INTEGER NOT NULL DEFAULT 0, final_rev INTEGER NOT NULL DEFAULT 0,"
        "durable_output_count INTEGER NOT NULL DEFAULT 0, attention_seq INTEGER NOT NULL DEFAULT 0,"
        "interaction_required_count INTEGER NOT NULL DEFAULT 0,"
        "interaction_required_kinds TEXT NOT NULL DEFAULT '', interaction_required_since INTEGER,"
        "interaction_state_rev INTEGER NOT NULL DEFAULT 0, started_at INTEGER NOT NULL,"
        "ended_at INTEGER, updated_at INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_expired "
        "ON serve_response_lifecycle(state, lease_expires_at) WHERE state = 'running';"
        "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_session "
        "ON serve_response_lifecycle(session_id, started_at DESC);"
        "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_terminal_retention "
        "ON serve_response_lifecycle(ended_at) WHERE state <> 'running';"
        "CREATE TABLE IF NOT EXISTS session_attention ("
        "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
        "latest_attention_seq INTEGER NOT NULL DEFAULT 0, response_id TEXT NOT NULL DEFAULT '',"
        "run_epoch INTEGER NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT '',"
        "started_rev INTEGER NOT NULL DEFAULT 0, final_rev INTEGER NOT NULL DEFAULT 0, terminal_at INTEGER,"
        "seen_through_seq INTEGER NOT NULL DEFAULT 0, seen_at INTEGER, updated_at INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS session_attention_unseen ON session_attention(latest_attention_seq DESC) "
        "WHERE latest_attention_seq > seen_through_seq;");
}

static int interactions_v55(sqlite3 *db) {
    static const char *const cols[][2] = {
        {"interaction_required_count", "INTEGER NOT NULL DEFAULT 0"},
        {"interaction_required_kinds", "TEXT NOT NULL DEFAULT ''"},
        {"interaction_required_since", "INTEGER"},
        {"interaction_state_rev", "INTEGER NOT NULL DEFAULT 0"},
    };
    for (unsigned i = 0; i < sizeof(cols) / sizeof(cols[0]); ++i) {
        int rc = migration_add_column(db, "serve_response_lifecycle", cols[i][0], cols[i][1]);
        if (rc != SQLITE_OK)
            return rc;
    }
    return SQLITE_OK;
}

/* Canonical bootstrap can leave an empty successor. Never drop a populated
 * successor to make way for the legacy table. */
static int steering_v56(sqlite3 *db) {
    int has_old = 0, has_new = 0;
    int rc = migration_has_table(db, "session_pending_interjections", &has_old);
    if (rc != SQLITE_OK || !has_old)
        return rc;
    rc = migration_has_table(db, "session_pending_steering", &has_new);
    if (rc != SQLITE_OK)
        return rc;
    if (has_new) {
        sqlite3_stmt *q = NULL;
        rc = sqlite3_prepare_v2(db, "SELECT session_id,id,message,display_text,attachment_summary,"
                                    "created_at,acceptance_sequence,origin,owner_kind,owner_id,owner_fence "
                                    "FROM session_pending_steering LIMIT 1", -1, &q, NULL);
        if (rc == SQLITE_OK) {
            rc = sqlite3_step(q);
            if (rc == SQLITE_DONE)
                rc = SQLITE_OK;
            else if (rc == SQLITE_ROW)
                rc = SQLITE_CONSTRAINT;
        }
        int finish = sqlite3_finalize(q);
        if (rc != SQLITE_OK || finish != SQLITE_OK)
            return rc != SQLITE_OK ? rc : finish;
    }
    return migration_exec(db,
        "DROP TABLE IF EXISTS session_pending_steering;"
        "ALTER TABLE session_pending_interjections RENAME TO session_pending_steering;"
        "DROP INDEX IF EXISTS idx_session_pending_interjections_order;"
        "ALTER TABLE session_pending_steering ADD COLUMN acceptance_sequence INTEGER NOT NULL DEFAULT 0;"
        "ALTER TABLE session_pending_steering ADD COLUMN origin TEXT NOT NULL DEFAULT 'legacy_unknown';"
        "ALTER TABLE session_pending_steering ADD COLUMN owner_kind TEXT NOT NULL DEFAULT '';"
        "ALTER TABLE session_pending_steering ADD COLUMN owner_id TEXT NOT NULL DEFAULT '';"
        "ALTER TABLE session_pending_steering ADD COLUMN owner_fence INTEGER NOT NULL DEFAULT 0;"
        "UPDATE session_pending_steering AS p SET acceptance_sequence = ("
        "SELECT COUNT(*) FROM session_pending_steering q WHERE q.session_id = p.session_id "
        "AND (q.created_at < p.created_at OR (q.created_at = p.created_at AND q.id <= p.id)));"
        "CREATE UNIQUE INDEX idx_session_pending_steering_order "
        "ON session_pending_steering(session_id, acceptance_sequence);"
        "CREATE TABLE IF NOT EXISTS session_steering_sequence ("
        "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE, sequence INTEGER NOT NULL);"
        "INSERT INTO session_steering_sequence(session_id, sequence) "
        "SELECT session_id, MAX(acceptance_sequence) FROM session_pending_steering GROUP BY session_id "
        "ON CONFLICT(session_id) DO UPDATE SET sequence = MAX(sequence, excluded.sequence);");
}

int session_schema_rush_v57(sqlite3 *db) {
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS session_rush_operations ("
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, request_id TEXT NOT NULL,"
        "source_response_id TEXT NOT NULL, source_epoch INTEGER NOT NULL, status TEXT NOT NULL,"
        "revision INTEGER NOT NULL DEFAULT 1, replacement_response_id TEXT, owner_fence INTEGER NOT NULL,"
        "reason TEXT NOT NULL DEFAULT '', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(session_id, request_id));"
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_session_rush_active ON session_rush_operations(session_id) "
        "WHERE status IN ('interrupting','waiting_for_settlement','starting');"
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_session_rush_replacement "
        "ON session_rush_operations(session_id, replacement_response_id) WHERE replacement_response_id IS NOT NULL;"
        "CREATE TABLE IF NOT EXISTS session_rush_entries ("
        "session_id TEXT NOT NULL, request_id TEXT NOT NULL, steering_id TEXT NOT NULL,"
        "acceptance_sequence INTEGER NOT NULL, payload TEXT NOT NULL, disposition TEXT NOT NULL DEFAULT 'claimed',"
        "PRIMARY KEY(session_id, request_id, steering_id),"
        "FOREIGN KEY(session_id, request_id) REFERENCES session_rush_operations(session_id, request_id) ON DELETE CASCADE);");
}

int session_schema_usage_v58(sqlite3 *db) {
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS session_model_usage ("
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, model TEXT NOT NULL, kind TEXT NOT NULL,"
        "input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,"
        "cached_input_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,"
        "llm_turns INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0,"
        "llm_ms INTEGER NOT NULL DEFAULT 0, tool_ms INTEGER NOT NULL DEFAULT 0,"
        "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(session_id, model, kind));");
}

static int timing_v59(sqlite3 *db) {
    /* Some v58 stores were stamped without creating the usage table. */
    int rc = session_schema_usage_v58(db);
    if (rc == SQLITE_OK)
        rc = migration_add_column(db, "session_model_usage", "llm_ms", "INTEGER NOT NULL DEFAULT 0");
    if (rc == SQLITE_OK)
        rc = migration_add_column(db, "session_model_usage", "tool_ms", "INTEGER NOT NULL DEFAULT 0");
    return rc;
}

#define PIN_RANK "(CASE WHEN COALESCE(pinned, FALSE) THEN COALESCE(pin_order, 9223372036854775807) ELSE 0 END),"

static int pin_order_v60(sqlite3 *db) {
    int rc = migration_add_column(db, "sessions", "pin_order", "INTEGER");
    if (rc != SQLITE_OK)
        return rc;
    /* Backfill before installing the rank-sensitive audit trigger. */
    return migration_exec(db,
        "UPDATE sessions SET pin_order = NULL WHERE pin_order IS NOT NULL AND NOT COALESCE(pinned, FALSE);"
        "WITH ranked AS (SELECT id, ROW_NUMBER() OVER ("
        "ORDER BY COALESCE(last_message_at, last_user_message_at, created_at) DESC, number DESC, id"
        ") AS pin_rank FROM sessions WHERE COALESCE(pinned, FALSE)) "
        "UPDATE sessions SET pin_order = (SELECT pin_rank FROM ranked WHERE ranked.id = sessions.id) "
        "WHERE COALESCE(pinned, FALSE);"
        "DROP INDEX IF EXISTS idx_sessions_sidebar_activity;"
        "DROP INDEX IF EXISTS idx_sessions_sidebar_last_user_activity;"
        "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_pin_activity ON sessions(archived,"
        "COALESCE(pinned, FALSE) DESC," PIN_RANK "COALESCE(last_message_at, last_user_message_at, created_at) DESC);"
        "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_pin_last_user_activity ON sessions(archived,"
        "COALESCE(pinned, FALSE) DESC," PIN_RANK "COALESCE(last_user_message_at, created_at) DESC);"
        "DROP TRIGGER IF EXISTS session_change_log_session_metadata;"
        "CREATE TRIGGER session_change_log_session_metadata "
        "AFTER UPDATE OF name, generated_short_title, generated_long_title, provider_key, model, agent, tools, mcp, "
        "cwd, worktree_dir, archived, pinned, pin_order ON sessions "
        "WHEN OLD.name IS NOT NEW.name OR OLD.generated_short_title IS NOT NEW.generated_short_title "
        "OR OLD.generated_long_title IS NOT NEW.generated_long_title OR OLD.provider_key IS NOT NEW.provider_key "
        "OR OLD.model IS NOT NEW.model OR OLD.agent IS NOT NEW.agent OR OLD.tools IS NOT NEW.tools "
        "OR OLD.mcp IS NOT NEW.mcp OR OLD.cwd IS NOT NEW.cwd OR OLD.worktree_dir IS NOT NEW.worktree_dir "
        "OR OLD.archived IS NOT NEW.archived OR OLD.pinned IS NOT NEW.pinned OR OLD.pin_order IS NOT NEW.pin_order "
        "BEGIN INSERT INTO session_change_log(kind, session_id, project_id, transcript_rev, status) "
        "VALUES ('session.metadata_changed', NEW.id, COALESCE(NEW.project_id, ''), "
        "COALESCE(NEW.transcript_rev, 0), COALESCE(NEW.status, '')); END;");
}

static int project_order_v61(sqlite3 *db) {
    int rc = migration_add_column(db, "projects", "sort_order", "INTEGER");
    if (rc != SQLITE_OK)
        return rc;
    /* Include archived projects in the ranking, but not archived or child sessions in activity. */
    return migration_exec(db,
        "WITH activity AS ("
        "SELECT project_id, MAX(COALESCE(last_message_at, last_user_message_at, created_at)) AS last_activity "
        "FROM sessions WHERE project_id IS NOT NULL AND parent_id IS NULL AND archived = FALSE GROUP BY project_id"
        "), ranked AS (SELECT p.id, ROW_NUMBER() OVER ("
        "ORDER BY p.archived_at IS NOT NULL, a.last_activity IS NULL, a.last_activity DESC, LOWER(p.name) || p.id, p.id"
        ") AS project_rank FROM projects p LEFT JOIN activity a ON a.project_id = p.id) "
        "UPDATE projects SET sort_order = (SELECT project_rank FROM ranked WHERE ranked.id = projects.id) "
        "WHERE sort_order IS NULL;"
        "DROP TRIGGER IF EXISTS session_change_log_project_update;"
        "CREATE TRIGGER session_change_log_project_update "
        "AFTER UPDATE OF name, canonical_dir, archived_at, sort_order ON projects "
        "WHEN OLD.name IS NOT NEW.name OR OLD.canonical_dir IS NOT NEW.canonical_dir "
        "OR OLD.archived_at IS NOT NEW.archived_at OR OLD.sort_order IS NOT NEW.sort_order "
        "BEGIN INSERT INTO session_change_log(kind, project_id) VALUES ('project.updated', NEW.id); END;");
}

static int agent_runs_v62(sqlite3 *db) {
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS session_agent_runs ("
        "child_session_id TEXT PRIMARY KEY, parent_session_id TEXT NOT NULL, agent_name TEXT NOT NULL,"
        "prompt TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL DEFAULT 1,"
        "run_status TEXT NOT NULL, stop_reason TEXT NOT NULL DEFAULT '', turns_used INTEGER NOT NULL DEFAULT 0,"
        "turns_granted INTEGER NOT NULL DEFAULT 500, output TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',"
        "owner_instance_id TEXT NOT NULL, updated_at DATETIME NOT NULL, collected_at DATETIME);"
        "CREATE INDEX IF NOT EXISTS idx_session_agent_runs_parent "
        "ON session_agent_runs(parent_session_id, updated_at);");
}

static int agent_delivery_v63(sqlite3 *db) {
    static const char *const cols[][2] = {
        {"base_dir", "TEXT NOT NULL DEFAULT ''"},
        {"parent_response_id", "TEXT NOT NULL DEFAULT ''"},
        {"run_generation", "INTEGER NOT NULL DEFAULT 0"},
        {"notify_when_done", "INTEGER NOT NULL DEFAULT 0"},
        {"notify_origin", "TEXT NOT NULL DEFAULT ''"},
        {"media_json", "TEXT NOT NULL DEFAULT '[]'"},
        {"notified_at", "DATETIME"},
        {"wake_suppressed", "INTEGER NOT NULL DEFAULT 0"},
    };
    for (unsigned i = 0; i < sizeof(cols) / sizeof(cols[0]); ++i) {
        int rc = migration_add_column(db, "session_agent_runs", cols[i][0], cols[i][1]);
        if (rc != SQLITE_OK)
            return rc;
    }
    return migration_exec(db,
        "CREATE INDEX IF NOT EXISTS idx_session_agent_runs_pending ON session_agent_runs(parent_session_id, updated_at) "
        "WHERE notify_origin != '' AND notified_at IS NULL AND collected_at IS NULL AND wake_suppressed=0;");
}

int session_migrate_activity(sqlite3 *db, int step) {
    switch (step) {
    case 53: return audit_identity_v53(db);
    case 54: return attention_v54(db);
    case 55: return interactions_v55(db);
    case 56: return steering_v56(db);
    case 57: return session_schema_rush_v57(db);
    case 58: return session_schema_usage_v58(db);
    case 59: return timing_v59(db);
    case 60: return pin_order_v60(db);
    case 61: return project_order_v61(db);
    case 62: return agent_runs_v62(db);
    case 63: return agent_delivery_v63(db);
    default: return SQLITE_MISUSE;
    }
}
