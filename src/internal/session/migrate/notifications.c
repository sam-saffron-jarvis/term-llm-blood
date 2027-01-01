#include "internal/session/migrate/session_migrate.h"

// v49 reconciliation can leave all, some or none of the outbox columns.
// A legacy pending row has no verified turn owner and must not be delivered.
static int notification_ownership(sqlite3 *db) {
    static const struct { const char *name; int numeric; } columns[] = {
        {"turn_id", 0}, {"window_id", 0}, {"document_id", 0}, {"source", 0},
        {"store_instance_id", 0}, {"session_id", 0}, {"attention_seq", 1}, {"run_epoch", 1},
        {"outcome", 0}, {"expires_at", 1}, {"claim_owner", 0}, {"claim_token", 0},
        {"claim_expires_at", 1},
    };
    for (size_t i = 0; i < sizeof columns / sizeof columns[0]; i++) {
        int rc = migration_add_column(db, "completion_push_outbox", columns[i].name,
                                columns[i].numeric ? "INTEGER NOT NULL DEFAULT 0" : "TEXT NOT NULL DEFAULT ''");
        if (rc)
            return rc;
    }
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS notification_turns (turn_id TEXT PRIMARY KEY,"
        "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,current_response_id TEXT NOT NULL,"
        "state TEXT NOT NULL DEFAULT 'running',subscription_id TEXT NOT NULL DEFAULT '',"
        "window_id TEXT NOT NULL DEFAULT '',document_id TEXT NOT NULL DEFAULT '',source TEXT NOT NULL DEFAULT '',"
        "created_at INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS idx_notification_turn_session ON notification_turns(session_id,state);"
        "CREATE TABLE IF NOT EXISTS notification_response_turns ("
        "response_id TEXT PRIMARY KEY REFERENCES serve_response_lifecycle(response_id) ON DELETE CASCADE,"
        "turn_id TEXT NOT NULL REFERENCES notification_turns(turn_id) ON DELETE CASCADE);"
        "CREATE TABLE IF NOT EXISTS notification_awaited_agents ("
        "turn_id TEXT NOT NULL REFERENCES notification_turns(turn_id) ON DELETE CASCADE,response_id TEXT NOT NULL,"
        "child_session_id TEXT NOT NULL,run_generation INTEGER NOT NULL,PRIMARY KEY(turn_id,child_session_id));"
        "CREATE TABLE IF NOT EXISTS notification_incorporated_agents ("
        "response_id TEXT NOT NULL REFERENCES serve_response_lifecycle(response_id) ON DELETE CASCADE,"
        "child_session_id TEXT NOT NULL,run_generation INTEGER NOT NULL,PRIMARY KEY(response_id,child_session_id));"
        "CREATE TABLE IF NOT EXISTS notification_pending_calls ("
        "turn_id TEXT NOT NULL REFERENCES notification_turns(turn_id) ON DELETE CASCADE,"
        "response_id TEXT NOT NULL,call_id TEXT NOT NULL,PRIMARY KEY(turn_id,call_id));"
        "CREATE TABLE IF NOT EXISTS notification_rush_origins (session_id TEXT NOT NULL,request_id TEXT NOT NULL,"
        "origin TEXT NOT NULL,PRIMARY KEY(session_id,request_id),FOREIGN KEY(session_id,request_id) "
        "REFERENCES session_rush_operations(session_id,request_id) ON DELETE CASCADE);"
        "CREATE TABLE IF NOT EXISTS notification_presence (window_id TEXT PRIMARY KEY,source TEXT NOT NULL,"
        "document_id TEXT NOT NULL,subscription_id TEXT NOT NULL,sequence INTEGER NOT NULL,"
        "active INTEGER NOT NULL,expires_at INTEGER NOT NULL);"
        "CREATE TABLE IF NOT EXISTS notification_documents (document_id TEXT PRIMARY KEY,window_id TEXT NOT NULL,"
        "subscription_id TEXT NOT NULL,sequence INTEGER NOT NULL,retired INTEGER NOT NULL DEFAULT 0);"
        "CREATE TABLE IF NOT EXISTS notification_steering_origins (session_id TEXT NOT NULL,steering_id TEXT NOT NULL,"
        "origin TEXT NOT NULL,validated INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(session_id,steering_id),"
        "FOREIGN KEY(session_id,steering_id) REFERENCES session_pending_steering(session_id,id) ON DELETE CASCADE);"
        "CREATE TRIGGER IF NOT EXISTS notification_attention_seen AFTER UPDATE OF seen_through_seq "
        "ON session_attention BEGIN UPDATE completion_push_outbox SET status='dead',last_error='read',"
        "claim_token='',claim_owner='' WHERE session_id=NEW.session_id AND attention_seq<=NEW.seen_through_seq "
        "AND status='pending' AND turn_id!='';END;"
        "CREATE TRIGGER IF NOT EXISTS notification_subscription_deleted AFTER DELETE ON push_subscriptions BEGIN "
        "UPDATE completion_push_outbox SET status='dead',last_error='subscription deleted',claim_token='',"
        "claim_owner='' WHERE subscription_id=OLD.id AND status='pending';"
        "UPDATE notification_turns SET subscription_id='' WHERE subscription_id=OLD.id;"
        "DELETE FROM notification_presence WHERE subscription_id=OLD.id;END;"
        "CREATE TRIGGER IF NOT EXISTS notification_subscription_stale AFTER UPDATE OF status ON push_subscriptions "
        "WHEN NEW.status!='active' BEGIN UPDATE completion_push_outbox SET status='dead',"
        "last_error='subscription inactive',claim_token='',claim_owner='' WHERE subscription_id=NEW.id "
        "AND status='pending';UPDATE notification_turns SET subscription_id='' WHERE subscription_id=NEW.id;"
        "DELETE FROM notification_presence WHERE subscription_id=NEW.id;END;"
        "UPDATE completion_push_outbox SET status='dead',last_error='legacy automatic notification retired' "
        "WHERE status='pending';");
}

// Display attribution on new messages is not a grant of linked device ownership.
static int authors(sqlite3 *db) {
    int rc = migration_add_column(db, "messages", "author_id", "TEXT NOT NULL DEFAULT ''");
    if (!rc)
        rc = migration_add_column(db, "sessions", "created_by", "TEXT NOT NULL DEFAULT ''");
    if (rc)
        return rc;
    return migration_exec(db,
        "CREATE TABLE IF NOT EXISTS authors (id TEXT PRIMARY KEY,display_name TEXT NOT NULL,"
        "email TEXT NOT NULL DEFAULT '',updated_at TIMESTAMP NOT NULL);"
        "CREATE INDEX IF NOT EXISTS idx_messages_session_author ON messages(session_id,author_id) "
        "WHERE author_id <> '';"
        "CREATE TRIGGER IF NOT EXISTS messages_created_by_insert AFTER INSERT ON messages "
        "WHEN NEW.role='user' AND NEW.author_id<>'' AND COALESCE(NEW.compaction_tail,FALSE)=FALSE BEGIN "
        "UPDATE sessions SET created_by=NEW.author_id WHERE id=NEW.session_id AND created_by='' "
        "AND NOT EXISTS (SELECT 1 FROM messages WHERE session_id=NEW.session_id AND role='user' AND id<>NEW.id);END;");
}

int session_migrate_notifications(sqlite3 *db, int step) {
    int rc;
    switch (step) {
    case 64:
        return migration_add_column(db, "sessions", "model_policy", "TEXT");
    case 65:
        rc = migration_add_column(db, "session_attention", "seen_rev", "INTEGER NOT NULL DEFAULT 0");
        return rc ? rc : migration_add_column(db, "session_attention", "seen_source", "TEXT");
    case 66:
        return migration_exec(db, "UPDATE session_agent_runs SET notified_at=CURRENT_TIMESTAMP WHERE notify_when_done=0 "
                            "AND run_status IN ('completed','turn_limit','cancelled','interrupted','failed') "
                            "AND stop_reason!='host_restarted' AND notified_at IS NULL AND collected_at IS NULL");
    case 67:
        return migration_add_column(db, "push_subscriptions", "client_kind",
                              "TEXT NOT NULL DEFAULT 'browser' CHECK (client_kind IN ('browser','app'))");
    case 68:
        return notification_ownership(db);
    case 69:
        return authors(db);
    case 70:
        return migration_add_column(db, "sessions", "last_context_window", "INTEGER NOT NULL DEFAULT 0");
    case 71:
        return migration_exec(db, "CREATE TABLE IF NOT EXISTS linked_tool_handoffs ("
                            "message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,"
                            "response_id TEXT NOT NULL,device_id TEXT NOT NULL,pending_call_ids TEXT NOT NULL);");
    case 72:
        return migration_exec(db, "CREATE TABLE IF NOT EXISTS linked_tool_receipts ("
                            "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,"
                            "device_id TEXT NOT NULL,client_key TEXT NOT NULL,fingerprint TEXT NOT NULL,"
                            "response_id TEXT NOT NULL REFERENCES serve_response_lifecycle(response_id) ON DELETE CASCADE,"
                            "PRIMARY KEY(session_id,device_id,client_key));"
                            "CREATE INDEX IF NOT EXISTS linked_tool_receipts_response ON linked_tool_receipts(response_id);");
    default:
        return SQLITE_MISUSE;
    }
}
