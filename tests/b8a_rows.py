"""Synthetic session schemas at v2 and v26, from the pinned Go transitions.

Kept as SQL rather than database images so the rows, constraints and legacy
triggers are inspectable and no corpus or executable is needed to create them.
"""

import json
import sqlite3
from contextlib import closing


BASE_SESSION_COLUMNS = """
    id TEXT PRIMARY KEY, name TEXT, summary TEXT, provider TEXT NOT NULL,
    model TEXT NOT NULL, cwd TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, archived BOOLEAN DEFAULT FALSE,
    parent_id TEXT REFERENCES sessions(id), search BOOLEAN DEFAULT FALSE,
    tools TEXT, mcp TEXT, user_turns INTEGER DEFAULT 0, llm_turns INTEGER DEFAULT 0,
    tool_calls INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    status TEXT DEFAULT 'active', tags TEXT
"""
V26_SESSION_COLUMNS = """
    , mode TEXT DEFAULT 'chat', agent TEXT, number INTEGER, cached_input_tokens INTEGER DEFAULT 0,
    provider_key TEXT, compaction_seq INTEGER DEFAULT -1, cache_write_tokens INTEGER DEFAULT 0,
    generated_short_title TEXT, generated_long_title TEXT, title_source TEXT, title_generated_at TIMESTAMP,
    title_basis_msg_seq INTEGER DEFAULT 0, origin TEXT DEFAULT 'tui', pinned BOOLEAN DEFAULT FALSE,
    title_skipped_at TIMESTAMP, last_user_message_at TIMESTAMP, last_total_tokens INTEGER DEFAULT 0,
    last_message_count INTEGER DEFAULT 0, reasoning_effort TEXT, last_message_at TIMESTAMP,
    compaction_count INTEGER DEFAULT 0, message_count INTEGER DEFAULT 0
"""
V26_OBJECTS = """
CREATE INDEX idx_sessions_status ON sessions(status);
CREATE INDEX idx_sessions_mode ON sessions(mode);
CREATE UNIQUE INDEX idx_sessions_number ON sessions(number);
CREATE INDEX idx_sessions_origin ON sessions(origin);
CREATE INDEX idx_sessions_pinned ON sessions(pinned);
CREATE INDEX idx_sessions_title_skipped ON sessions(archived, title_skipped_at, updated_at DESC);
CREATE INDEX idx_sessions_last_user_msg ON sessions(last_user_message_at DESC);
CREATE INDEX idx_sessions_last_message ON sessions(last_message_at DESC);
CREATE UNIQUE INDEX idx_messages_session_sequence ON messages(session_id, sequence);
CREATE INDEX idx_messages_session_role ON messages(session_id, role);
CREATE TABLE push_subscriptions (
    id TEXT PRIMARY KEY, endpoint TEXT NOT NULL UNIQUE,
    key_p256dh TEXT NOT NULL, key_auth TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')), last_used_at TEXT
);
"""


def create(path, version):
    assert version in (2, 26)
    path.touch(mode=0o600, exist_ok=False)
    older = version == 2
    roles = "'user','assistant','system','tool'"
    if not older:
        roles += ",'developer','event'"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(f"""
        PRAGMA foreign_keys=ON;
        CREATE TABLE schema_version(version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES ({version});
        CREATE TABLE sessions ({BASE_SESSION_COLUMNS}{'' if older else V26_SESSION_COLUMNS});
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ({roles})),
            parts TEXT NOT NULL, text_content TEXT, duration_ms INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, sequence INTEGER NOT NULL
            {'' if older else ', turn_index INTEGER DEFAULT 0, compaction_tail BOOLEAN DEFAULT FALSE'}
        );
        CREATE INDEX idx_sessions_updated_at ON sessions(updated_at DESC);
        CREATE INDEX idx_messages_session_id ON messages(session_id, sequence);
        CREATE VIRTUAL TABLE messages_fts USING fts5(text_content, content='messages', content_rowid='id');
        CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, text_content) VALUES (new.id, new.text_content);
        END;
        CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, text_content) VALUES ('delete', old.id, old.text_content);
        END;
        CREATE TRIGGER messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, text_content) VALUES ('delete', old.id, old.text_content);
            INSERT INTO messages_fts(rowid, text_content) VALUES (new.id, new.text_content);
        END;
        """)
        if older:
            return
        # The V26 counter treated tool-only assistants and internal summaries as
        # bubbles; V27 replaces these triggers and recalculates existing rows.
        before = "(COALESCE(old.compaction_tail, FALSE) = FALSE AND old.role IN ('user','assistant'))"
        after = before.replace('old.', 'new.')
        db.executescript(V26_OBJECTS + f"""
        CREATE TRIGGER messages_count_ai AFTER INSERT ON messages WHEN {after} BEGIN
            UPDATE sessions SET message_count = COALESCE(message_count, 0) + 1 WHERE id = new.session_id;
        END;
        CREATE TRIGGER messages_count_ad AFTER DELETE ON messages WHEN {before} BEGIN
            UPDATE sessions SET message_count = COALESCE(message_count, 0) - 1 WHERE id = old.session_id;
        END;
        CREATE TRIGGER messages_count_au AFTER UPDATE ON messages
        WHEN old.session_id <> new.session_id OR ({before} <> {after}) BEGIN
            UPDATE sessions SET message_count = COALESCE(message_count, 0) - CASE WHEN {before} THEN 1 ELSE 0 END
            WHERE id = old.session_id;
            UPDATE sessions SET message_count = COALESCE(message_count, 0) + CASE WHEN {after} THEN 1 ELSE 0 END
            WHERE id = new.session_id;
        END;
        """)


def add_message(db, ident, session, role, text, date, seq, *, tail=None, parts=None):
    if parts is None:
        parts = [{'type': 'text', 'text': text}] if text is not None else []
    row = (ident, session, role, json.dumps(parts, ensure_ascii=False), text, date, seq)
    if tail is None:
        db.execute('INSERT INTO messages(id,session_id,role,parts,text_content,created_at,sequence) '
                   'VALUES (?,?,?,?,?,?,?)', row)
    else:
        db.execute('INSERT INTO messages(id,session_id,role,parts,text_content,created_at,sequence,compaction_tail) '
                   'VALUES (?,?,?,?,?,?,?,?)', (*row, tail))
