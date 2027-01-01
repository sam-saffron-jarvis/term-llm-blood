#include "internal/session/migrate/session_migrate.h"

static const char redo[] =
    "CREATE TABLE IF NOT EXISTS session_redo ("
    "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
    "stack_pos INTEGER NOT NULL,suffix TEXT NOT NULL,metadata TEXT NOT NULL,"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    "PRIMARY KEY(session_id,stack_pos));";

static const char branches[] =
    "CREATE TABLE IF NOT EXISTS session_branches ("
    "child_session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
    "parent_session_id TEXT NOT NULL,fork_after_message_id INTEGER,"
    "fork_after_sequence INTEGER NOT NULL,idempotency_key TEXT NOT NULL DEFAULT '',"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);"
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_session_branches_idempotency "
    "ON session_branches(parent_session_id,idempotency_key) WHERE idempotency_key <> '';"
    "CREATE INDEX IF NOT EXISTS idx_session_branches_parent ON session_branches(parent_session_id);";

static const char workspace[] =
    "CREATE TABLE IF NOT EXISTS session_workspace_grants ("
    "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
    "id TEXT NOT NULL,path TEXT NOT NULL,access TEXT NOT NULL CHECK(access IN ('read','write')),"
    "provenance TEXT NOT NULL,rationale TEXT NOT NULL,created_at TIMESTAMP NOT NULL,"
    "updated_at TIMESTAMP NOT NULL,PRIMARY KEY(session_id,id),UNIQUE(session_id,path));"
    "CREATE INDEX IF NOT EXISTS idx_session_workspace_grants_session "
    "ON session_workspace_grants(session_id,created_at,id);";

static const char projects[] =
    "CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY,name TEXT NOT NULL,"
    "canonical_dir TEXT NOT NULL UNIQUE,is_bootstrap INTEGER NOT NULL DEFAULT 0,"
    "created_at DATETIME NOT NULL,updated_at DATETIME NOT NULL,last_used_at DATETIME NOT NULL,"
    "archived_at DATETIME);"
    "CREATE INDEX IF NOT EXISTS idx_projects_recent ON projects(archived_at,last_used_at DESC);"
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_single_bootstrap ON projects(is_bootstrap) "
    "WHERE is_bootstrap = 1;"
    "CREATE INDEX IF NOT EXISTS idx_sessions_project_activity "
    "ON sessions(project_id,pinned DESC,last_message_at DESC,number DESC);";

#define SESSION_SCHEMA_OUTBOX_BEGIN \
    "CREATE TABLE IF NOT EXISTS completion_push_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT," \
    "event_id TEXT NOT NULL UNIQUE,response_id TEXT NOT NULL,subscription_id TEXT NOT NULL," \
    "payload BLOB NOT NULL,status TEXT NOT NULL DEFAULT 'pending' " \
    "CHECK(status IN ('pending','delivered','dead')),attempt_count INTEGER NOT NULL DEFAULT 0," \
    "next_attempt_at TEXT NOT NULL DEFAULT (datetime('now')),last_error TEXT NOT NULL DEFAULT ''," \
    "created_at TEXT NOT NULL DEFAULT (datetime('now'))," \
    "updated_at TEXT NOT NULL DEFAULT (datetime('now')),"

#define SESSION_SCHEMA_OUTBOX_END \
    "UNIQUE(response_id,subscription_id));" \
    "CREATE INDEX IF NOT EXISTS idx_completion_push_outbox_due " \
    "ON completion_push_outbox(status,next_attempt_at,id);"

static const char canonical_outbox[] = SESSION_SCHEMA_OUTBOX_BEGIN
    "turn_id TEXT NOT NULL DEFAULT '',window_id TEXT NOT NULL DEFAULT '',"
    "document_id TEXT NOT NULL DEFAULT '',source TEXT NOT NULL DEFAULT '',"
    "store_instance_id TEXT NOT NULL DEFAULT '',session_id TEXT NOT NULL DEFAULT '',"
    "attention_seq INTEGER NOT NULL DEFAULT 0,run_epoch INTEGER NOT NULL DEFAULT 0,"
    "outcome TEXT NOT NULL DEFAULT '',expires_at INTEGER NOT NULL DEFAULT 0,"
    "claim_owner TEXT NOT NULL DEFAULT '',claim_token TEXT NOT NULL DEFAULT '',"
    "claim_expires_at INTEGER NOT NULL DEFAULT 0," SESSION_SCHEMA_OUTBOX_END;

static const char client_message_index[] =
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client_message_id "
    "ON messages(session_id,client_message_id) WHERE client_message_id <> '';";

int session_schema_change_log_v52(sqlite3 *db) {
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS session_change_log (sequence INTEGER PRIMARY KEY AUTOINCREMENT,"
        "kind TEXT NOT NULL,session_id TEXT NOT NULL DEFAULT '',project_id TEXT NOT NULL DEFAULT '',"
        "transcript_rev INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT '',"
        "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_insert AFTER INSERT ON sessions BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('session.created',NEW.id,COALESCE(NEW.project_id,''),COALESCE(NEW.transcript_rev,0),"
        "COALESCE(NEW.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_delete AFTER DELETE ON sessions BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('session.deleted',OLD.id,COALESCE(OLD.project_id,''),COALESCE(OLD.transcript_rev,0),"
        "COALESCE(OLD.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_metadata "
        "AFTER UPDATE OF name,generated_short_title,generated_long_title,provider_key,model,agent,tools,"
        "mcp,cwd,worktree_dir,archived,pinned ON sessions "
        "WHEN OLD.name IS NOT NEW.name OR OLD.generated_short_title IS NOT NEW.generated_short_title "
        "OR OLD.generated_long_title IS NOT NEW.generated_long_title OR OLD.provider_key IS NOT NEW.provider_key "
        "OR OLD.model IS NOT NEW.model OR OLD.agent IS NOT NEW.agent OR OLD.tools IS NOT NEW.tools "
        "OR OLD.mcp IS NOT NEW.mcp OR OLD.cwd IS NOT NEW.cwd OR OLD.worktree_dir IS NOT NEW.worktree_dir "
        "OR OLD.archived IS NOT NEW.archived OR OLD.pinned IS NOT NEW.pinned BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('session.metadata_changed',NEW.id,COALESCE(NEW.project_id,''),COALESCE(NEW.transcript_rev,0),"
        "COALESCE(NEW.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_project AFTER UPDATE OF project_id ON sessions "
        "WHEN OLD.project_id IS NOT NEW.project_id BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('project.membership_changed',NEW.id,COALESCE(NEW.project_id,''),COALESCE(NEW.transcript_rev,0),"
        "COALESCE(NEW.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_transcript AFTER UPDATE OF transcript_rev ON sessions "
        "WHEN OLD.transcript_rev IS NOT NEW.transcript_rev BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('session.transcript_changed',NEW.id,COALESCE(NEW.project_id,''),COALESCE(NEW.transcript_rev,0),"
        "COALESCE(NEW.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_session_status AFTER UPDATE OF status ON sessions "
        "WHEN OLD.status IS NOT NEW.status BEGIN "
        "INSERT INTO session_change_log(kind,session_id,project_id,transcript_rev,status) "
        "VALUES ('session.status_changed',NEW.id,COALESCE(NEW.project_id,''),COALESCE(NEW.transcript_rev,0),"
        "COALESCE(NEW.status,''));END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_project_insert AFTER INSERT ON projects BEGIN "
        "INSERT INTO session_change_log(kind,project_id) VALUES ('project.created',NEW.id);END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_project_update "
        "AFTER UPDATE OF name,canonical_dir,archived_at ON projects "
        "WHEN OLD.name IS NOT NEW.name OR OLD.canonical_dir IS NOT NEW.canonical_dir "
        "OR OLD.archived_at IS NOT NEW.archived_at BEGIN "
        "INSERT INTO session_change_log(kind,project_id) VALUES ('project.updated',NEW.id);END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_project_delete AFTER DELETE ON projects BEGIN "
        "INSERT INTO session_change_log(kind,project_id) VALUES ('project.deleted',OLD.id);END;"
        "CREATE TRIGGER IF NOT EXISTS session_change_log_trim AFTER INSERT ON session_change_log "
        "WHEN (NEW.sequence % 256) = 0 BEGIN "
        "DELETE FROM session_change_log WHERE sequence <= NEW.sequence - 8192;END;");
}

static const char canonical_support[] =
    "CREATE INDEX IF NOT EXISTS idx_sessions_updated_at ON sessions(updated_at DESC);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_mode ON sessions(mode);"
    "CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id,sequence);"
    "CREATE INDEX IF NOT EXISTS idx_messages_session_role ON messages(session_id,role);"
    "CREATE INDEX IF NOT EXISTS idx_messages_role_id ON messages(role,id);"
    "CREATE INDEX IF NOT EXISTS idx_messages_role_created_id ON messages(role,created_at,id);"
    "CREATE TABLE IF NOT EXISTS session_provider_state ("
    "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,provider_key TEXT NOT NULL,"
    "state BLOB NOT NULL,updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
    "PRIMARY KEY(session_id,provider_key));"
    "CREATE TABLE IF NOT EXISTS session_plans ("
    "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,snapshot TEXT NOT NULL,"
    "version INTEGER NOT NULL DEFAULT 1,updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);"
    "CREATE TABLE IF NOT EXISTS session_pending_steering ("
    "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,id TEXT NOT NULL,message TEXT NOT NULL,"
    "display_text TEXT NOT NULL DEFAULT '',attachment_summary TEXT NOT NULL DEFAULT '',"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,acceptance_sequence INTEGER NOT NULL DEFAULT 0,"
    "origin TEXT NOT NULL DEFAULT 'legacy_unknown',owner_kind TEXT NOT NULL DEFAULT '',"
    "owner_id TEXT NOT NULL DEFAULT '',owner_fence INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(session_id,id));"
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_session_pending_steering_order "
    "ON session_pending_steering(session_id,acceptance_sequence);"
    "CREATE TABLE IF NOT EXISTS session_steering_sequence ("
    "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,sequence INTEGER NOT NULL);"
    "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY,value TEXT);"
    "CREATE TABLE IF NOT EXISTS push_subscriptions (id TEXT PRIMARY KEY,endpoint TEXT NOT NULL UNIQUE,"
    "key_p256dh TEXT NOT NULL,key_auth TEXT NOT NULL,client_kind TEXT NOT NULL DEFAULT 'browser' "
    "CHECK(client_kind IN ('browser','app')),status TEXT NOT NULL DEFAULT 'active',vapid_key_id TEXT NOT NULL DEFAULT '',"
    "created_at TEXT NOT NULL DEFAULT (datetime('now')),updated_at TEXT NOT NULL DEFAULT '',last_used_at TEXT,"
    "last_failure_code TEXT NOT NULL DEFAULT '',last_failure TEXT NOT NULL DEFAULT '',last_failure_at TEXT);";

static const char canonical_fts[] =
    "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(text_content,content='messages',content_rowid='id');"
    "CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN "
    "INSERT INTO messages_fts(rowid,text_content) VALUES (new.id,new.text_content);END;"
    "CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN "
    "INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES ('delete',old.id,old.text_content);END;"
    "CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE OF text_content ON messages BEGIN "
    "INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES ('delete',old.id,old.text_content);"
    "INSERT INTO messages_fts(rowid,text_content) VALUES (new.id,new.text_content);END;";

static const char canonical_attention[] =
    "CREATE TABLE IF NOT EXISTS serve_response_lifecycle (response_id TEXT PRIMARY KEY,"
    "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,run_epoch INTEGER NOT NULL,"
    "state TEXT NOT NULL CHECK(state IN ('running','completed','failed','cancelled','orphaned')),"
    "owner_instance_id TEXT NOT NULL,fencing_token INTEGER NOT NULL,lease_expires_at INTEGER NOT NULL,"
    "started_rev INTEGER NOT NULL DEFAULT 0,final_rev INTEGER NOT NULL DEFAULT 0,"
    "durable_output_count INTEGER NOT NULL DEFAULT 0,attention_seq INTEGER NOT NULL DEFAULT 0,"
    "interaction_required_count INTEGER NOT NULL DEFAULT 0,interaction_required_kinds TEXT NOT NULL DEFAULT '',"
    "interaction_required_since INTEGER,interaction_state_rev INTEGER NOT NULL DEFAULT 0,"
    "started_at INTEGER NOT NULL,ended_at INTEGER,updated_at INTEGER NOT NULL,"
    "active_ms INTEGER,active_seq INTEGER NOT NULL DEFAULT 0);"
    "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_expired "
    "ON serve_response_lifecycle(state,lease_expires_at) WHERE state = 'running';"
    "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_session ON serve_response_lifecycle(session_id,started_at DESC);"
    "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_terminal_retention "
    "ON serve_response_lifecycle(ended_at) WHERE state <> 'running';"
    "CREATE TABLE IF NOT EXISTS session_attention (session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
    "latest_attention_seq INTEGER NOT NULL DEFAULT 0,response_id TEXT NOT NULL DEFAULT '',"
    "run_epoch INTEGER NOT NULL DEFAULT 0,outcome TEXT NOT NULL DEFAULT '',started_rev INTEGER NOT NULL DEFAULT 0,"
    "final_rev INTEGER NOT NULL DEFAULT 0,terminal_at INTEGER,seen_through_seq INTEGER NOT NULL DEFAULT 0,"
    "seen_at INTEGER,seen_rev INTEGER NOT NULL DEFAULT 0,seen_source TEXT,updated_at INTEGER NOT NULL);"
    "CREATE INDEX IF NOT EXISTS session_attention_unseen ON session_attention(latest_attention_seq DESC) "
    "WHERE latest_attention_seq > seen_through_seq;"
    "CREATE INDEX IF NOT EXISTS serve_response_lifecycle_running_timed "
    "ON serve_response_lifecycle(session_id,fencing_token DESC) WHERE state = 'running' AND active_ms IS NOT NULL;";

static const char current_indexes[] =
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_sequence ON messages(session_id,sequence);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);"
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_number ON sessions(number);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_origin ON sessions(origin);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_pinned ON sessions(pinned);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_title_skipped ON sessions(archived,title_skipped_at,updated_at DESC);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_last_user_msg ON sessions(last_user_message_at DESC);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_last_message ON sessions(last_message_at DESC);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_activity ON sessions(archived,COALESCE(pinned,FALSE) DESC,"
    "COALESCE(last_message_at,last_user_message_at,created_at) DESC);"
    "CREATE INDEX IF NOT EXISTS idx_sessions_sidebar_last_user_activity "
    "ON sessions(archived,COALESCE(pinned,FALSE) DESC,COALESCE(last_user_message_at,created_at) DESC);";

static const char canonical_agent_runs[] =
    "CREATE TABLE IF NOT EXISTS session_agent_runs (child_session_id TEXT PRIMARY KEY,"
    "parent_session_id TEXT NOT NULL,agent_name TEXT NOT NULL,label TEXT NOT NULL DEFAULT '',"
    "prompt TEXT NOT NULL,model TEXT NOT NULL DEFAULT '',base_dir TEXT NOT NULL DEFAULT '',"
    "parent_response_id TEXT NOT NULL DEFAULT '',run_generation INTEGER NOT NULL DEFAULT 0,"
    "notify_when_done INTEGER NOT NULL DEFAULT 0,notify_origin TEXT NOT NULL DEFAULT '',"
    "media_json TEXT NOT NULL DEFAULT '[]',notified_at DATETIME,wake_suppressed INTEGER NOT NULL DEFAULT 0,"
    "started INTEGER NOT NULL DEFAULT 1,run_status TEXT NOT NULL,stop_reason TEXT NOT NULL DEFAULT '',"
    "turns_used INTEGER NOT NULL DEFAULT 0,turns_granted INTEGER NOT NULL DEFAULT 500,output TEXT NOT NULL DEFAULT '',"
    "error TEXT NOT NULL DEFAULT '',owner_instance_id TEXT NOT NULL,updated_at DATETIME NOT NULL,collected_at DATETIME);"
    "CREATE INDEX IF NOT EXISTS idx_session_agent_runs_parent ON session_agent_runs(parent_session_id,updated_at);"
    "CREATE INDEX IF NOT EXISTS idx_session_agent_runs_pending ON session_agent_runs(parent_session_id,updated_at) "
    "WHERE notify_origin != '' AND notified_at IS NULL AND collected_at IS NULL AND wake_suppressed=0;";

static int reconcile_v49(sqlite3 *db) {
    /* The pinned Go migration reconciles the canonical support objects here,
       including some objects newer than v49. Never recreate the primary
       sessions/messages tables: both must already exist in a checked history.
       The dispatcher normalizes the old version marker after this succeeds. */
    static const char *const support[] = {
        canonical_support, workspace, redo, branches, canonical_outbox, canonical_fts, projects,
    };
    int rc = SQLITE_OK;
    for (unsigned i = 0; !rc && i < sizeof(support) / sizeof(*support); i++)
        rc = migration_exec(db, support[i]);
    if (!rc) rc = session_schema_change_log_v52(db);
    if (!rc) rc = migration_exec(db, canonical_attention);
    if (!rc) rc = session_schema_rush_v57(db);
    if (!rc) rc = session_schema_usage_v58(db);
    if (!rc) rc = migration_exec(db, canonical_agent_runs);
    if (!rc) rc = session_migrate_usage(db, 80); /* Schema-only, as used by Go's v49. */
    if (!rc) rc = session_migrate_usage(db, 81);
    if (!rc) rc = migration_exec(db, current_indexes);
    if (!rc) rc = migration_exec(db, client_message_index);
    return rc ? rc : session_schema_message_count_v27(db);
}

static int push_lifecycle_v51(sqlite3 *db) {
    static const struct { const char *name, *def; } columns[] = {
        {"status", "TEXT NOT NULL DEFAULT 'active'"},
        {"vapid_key_id", "TEXT NOT NULL DEFAULT ''"},
        {"updated_at", "TEXT NOT NULL DEFAULT ''"},
        {"last_failure_code", "TEXT NOT NULL DEFAULT ''"},
        {"last_failure", "TEXT NOT NULL DEFAULT ''"},
        {"last_failure_at", "TEXT"},
    };
    for (unsigned i = 0; i < sizeof(columns) / sizeof(*columns); i++) {
        int rc = migration_add_column(db, "push_subscriptions", columns[i].name, columns[i].def);
        if (rc) return rc;
    }
    return migration_exec(db,
        "UPDATE push_subscriptions SET updated_at=COALESCE(NULLIF(updated_at,''),created_at,datetime('now'));"
        SESSION_SCHEMA_OUTBOX_BEGIN SESSION_SCHEMA_OUTBOX_END);
}

int session_migrate_sync(sqlite3 *db, int step) {
    int rc;
    switch (step) {
    case 42:
        rc = migration_add_column(db, "messages", "response_id", "TEXT NOT NULL DEFAULT ''");
        if (!rc) rc = migration_add_column(db, "messages", "assistant_segment_ordinal", "INTEGER NOT NULL DEFAULT -1");
        if (!rc) rc = migration_add_column(db, "messages", "segment_start_sequence", "INTEGER NOT NULL DEFAULT 0");
        if (!rc) rc = migration_add_column(db, "messages", "segment_end_sequence", "INTEGER NOT NULL DEFAULT 0");
        return rc;
    case 43:
        rc = migration_add_column(db, "messages", "client_message_id", "TEXT NOT NULL DEFAULT ''");
        return rc ? rc : migration_exec(db, client_message_index);
    case 44: return migration_exec(db, redo);
    case 45: return migration_exec(db, branches);
    case 46: return migration_exec(db, workspace);
    case 47: /* v48 repairs a released v47 missing any project objects. */
    case 48:
        rc = migration_add_column(db, "sessions", "project_id", "TEXT");
        return rc ? rc : migration_exec(db, projects);
    case 49: return reconcile_v49(db);
    case 50:
        return migration_exec(db,
            "CREATE TABLE IF NOT EXISTS session_pending_interjections ("
            "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,id TEXT NOT NULL,"
            "message TEXT NOT NULL,display_text TEXT NOT NULL DEFAULT '',attachment_summary TEXT NOT NULL DEFAULT '',"
            "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(session_id,id));"
            "CREATE INDEX IF NOT EXISTS idx_session_pending_interjections_order "
            "ON session_pending_interjections(session_id,created_at,id);");
    case 51: return push_lifecycle_v51(db);
    case 52: return session_schema_change_log_v52(db);
    default: return SQLITE_MISUSE;
    }
}
