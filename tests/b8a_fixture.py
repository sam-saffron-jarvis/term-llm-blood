"""Portable synthetic Go session history, with no corpus or executable oracle."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time


# Oldest supported schema from Go 721c9686, internal/session/sqlite_migrations_test.go,
# TestSessionOldestSupportedUnversionedFixtureMigratesWithData. Rows below are synthetic.
OLDEST_SCHEMA = """
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, name TEXT, summary TEXT, provider TEXT NOT NULL,
    model TEXT NOT NULL, cwd TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived BOOLEAN DEFAULT FALSE, parent_id TEXT REFERENCES sessions(id)
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','system','tool')),
    parts TEXT NOT NULL, text_content TEXT, duration_ms INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, sequence INTEGER NOT NULL
);
CREATE INDEX idx_sessions_updated_at ON sessions(updated_at DESC);
CREATE INDEX idx_messages_session_id ON messages(session_id,sequence);
CREATE VIRTUAL TABLE messages_fts USING fts5(text_content,content='messages',content_rowid='id');
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid,text_content) VALUES(new.id,new.text_content);
END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES('delete',old.id,old.text_content);
END;
CREATE TRIGGER messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts,rowid,text_content) VALUES('delete',old.id,old.text_content);
    INSERT INTO messages_fts(rowid,text_content) VALUES(new.id,new.text_content);
END;
"""

SESSION_ID = '20240102-030405-001122334455aabb'
NAME = 'Synthetic orchard history'
SUMMARY = 'Fictional tree observations'
QUEST = 'Observe the quinces near café 雪.'
REPLY = 'The mulberries are ripe.\nSecond line.'
START = '2024-01-02 03:04:05'
FINISH = '2024-01-02 03:04:07'
# Deliberately use descending IDs in chronological order, and insert in ID order.
MESSAGES = [(29, 'user', QUEST, None, START, 0), (7, 'assistant', REPLY, 37, FINISH, 1)]
HIGH_WATER = 365


def text_parts(text):
    return json.dumps([{'Type': 'text', 'Text': text}], ensure_ascii=False)


def seed(path, version, cwd):
    """Create legacy data or populate an initialized v87 DB (optionally reverse v87)."""
    assert version in (None, 0, 86, 87)
    early = version in (None, 0)
    if early:
        path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        if early:
            db.executescript(OLDEST_SCHEMA)
            if version == 0:
                db.executescript('CREATE TABLE schema_version(version INTEGER NOT NULL);'
                                 'INSERT INTO schema_version VALUES(0);')
        else:
            assert db.execute('SELECT version FROM schema_version').fetchall() == [(87,)]
            if version == 86:
                # Go spilldb.MigrateV87 only creates this table; there is no backfill.
                db.executescript('DROP TABLE session_spill_counters;'
                                 'UPDATE schema_version SET version=86 WHERE id=1;')
        db.execute('INSERT INTO sessions(id,name,summary,provider,model,cwd,created_at,updated_at)'
                   ' VALUES(?,?,?,?,?,?,?,?)',
                   (SESSION_ID, NAME, SUMMARY, 'fixture', 'tiny', str(cwd), START, FINISH))
        if not early:
            db.execute("UPDATE sessions SET number=42,mode='chat',status='complete' WHERE id=?",
                       (SESSION_ID,))
        db.executemany('INSERT INTO messages(id,session_id,role,parts,text_content,duration_ms,created_at,sequence)'
                       ' VALUES(?,?,?,?,?,?,?,?)',
                       [(mid, SESSION_ID, role, text_parts(text), text, ms, stamp, 9 if early else seq)
                        for mid, role, text, ms, stamp, seq in reversed(MESSAGES)])
        if not early:
            # A deleted high ID must remain reserved on the late/current copy paths.
            db.execute("INSERT INTO messages(id,session_id,role,parts,text_content,sequence) "
                       "VALUES(?,?,'assistant','[]','discardcanary',2)", (HIGH_WATER, SESSION_ID))
            db.execute('DELETE FROM messages WHERE id=?', (HIGH_WATER,))
        if version == 87:
            db.execute('INSERT INTO session_spill_counters(session_id,last_reserved) VALUES(?,?)',
                       (SESSION_ID, 6))
        db.commit()


def snapshot(path):
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_mode, info.st_mtime_ns,
            path.read_bytes(), sorted(x.name for x in path.parent.iterdir()))


class IsolatedCLI:
    """Run one copied CLI from a short private tree, with no helper/Go on PATH."""
    def __init__(self, binary, root):
        self.root = root
        source = Path(binary)
        assert source.is_absolute() and source.is_file(), 'use an absolute executable path'
        for name in ('bin', 'home', 'workspace', 'tmp', 'config', 'data', 'cache', 'state', 'runtime'):
            (root / name).mkdir(mode=0o700)
        self.binary = Path(shutil.copyfile(source, root / 'bin' / 'term-llm'))
        self.binary.chmod(0o700)
        assert list(self.binary.parent.iterdir()) == [self.binary]
        self.cwd = root / 'workspace'
        self.deadline = time.monotonic() + 75
        self.env = {f'XDG_{key}': str(root / val) for key, val in {
            'CONFIG_HOME': 'config', 'DATA_HOME': 'data', 'CACHE_HOME': 'cache',
            'STATE_HOME': 'state', 'RUNTIME_DIR': 'runtime',
        }.items()}
        self.env.update(PATH=str(self.binary.parent), HOME=str(root / 'home'), TMPDIR=str(root / 'tmp'),
                        TERM_LLM_SKIP_UPDATE_CHECK='1', TERM_LLM_OFFLINE='1', TERM='dumb',
                        LC_ALL='C.UTF-8', TZ='UTC')

    def run(self, *args):
        remaining = self.deadline - time.monotonic()
        assert remaining > 0, 'fixture exceeded wall-clock budget'
        result = subprocess.run([self.binary, *map(str, args)], cwd=self.cwd, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=min(8, remaining))
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        return result.stdout


def isolated_root():
    return TemporaryDirectory(prefix='b8a-', dir='/tmp')
