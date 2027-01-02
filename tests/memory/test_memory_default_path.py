import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def run(exe, env, *args, ok=True):
    proc = subprocess.run(
        [exe, "memory", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert (proc.returncode == 0) == ok, (exe, args, proc.returncode, proc.stderr, proc.stdout)
    return proc.stdout


def test_default_path_and_migration(binary):
    go = os.getenv("GO_TERM_LLM")
    with tempfile.TemporaryDirectory(prefix="blood-mem-default-") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        data = root / "data"
        cfg = root / "cfg"
        for d in (home, data, cfg):
            d.mkdir(mode=0o700)
        env = {
            "HOME": str(home),
            "XDG_DATA_HOME": str(data),
            "XDG_CONFIG_HOME": str(cfg),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "LC_ALL": "C.UTF-8",
        }

        # Default path without --db creates $XDG_DATA_HOME/term-llm/memory.db in WAL mode.
        run(binary, env, "--agent", "alpha", "fragments", "add", "fragments/default.md", "--content", "Default walnut note")
        db_path = data / "term-llm" / "memory.db"
        assert db_path.exists(), f"missing default memory DB at {db_path}"
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)

        rows = json.loads(run(binary, env, "--agent", "alpha", "search", "walnut", "--bm25-only", "--json"))
        assert [(r["agent"], r["path"]) for r in rows] == [("alpha", "fragments/default.md")]

        if go:
            go_rows = json.loads(run(go, env, "--agent", "alpha", "search", "walnut", "--bm25-only", "--json"))
            assert [(r["agent"], r["path"]) for r in go_rows] == [("alpha", "fragments/default.md")]
            run(go, env, "--agent", "alpha", "fragments", "add", "fragments/from-go.md", "--content", "Go chestnut note")
            blood_rows = json.loads(run(binary, env, "--agent", "alpha", "search", "chestnut", "--bm25-only", "--json"))
            assert [(r["agent"], r["path"]) for r in blood_rows] == [("alpha", "fragments/from-go.md")]

        # Auto-migrate a historical Go v1 memory database to v12 on open.
        legacy = root / "legacy-v1.db"
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript(
                """
                CREATE TABLE memory_fragments (
                    id TEXT PRIMARY KEY, agent TEXT NOT NULL, path TEXT NOT NULL, content TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'mine', created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
                    accessed_at DATETIME, access_count INTEGER NOT NULL DEFAULT 0,
                    decay_score REAL NOT NULL DEFAULT 1.0, pinned BOOLEAN NOT NULL DEFAULT 0
                );
                CREATE TABLE memory_embeddings (
                    fragment_id TEXT NOT NULL REFERENCES memory_fragments(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL, model TEXT NOT NULL, dimensions INTEGER NOT NULL,
                    vector BLOB NOT NULL, embedded_at DATETIME NOT NULL,
                    PRIMARY KEY (fragment_id, provider, model)
                );
                CREATE TABLE memory_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, content TEXT NOT NULL,
                    compact_content TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
                    trigger_desc TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL DEFAULT 0.5,
                    reinforcement_count INTEGER NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT (datetime('now')),
                    last_reinforced DATETIME NOT NULL DEFAULT (datetime('now'))
                );
                CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO memory_meta VALUES ('schema_version', '1');
                INSERT INTO memory_fragments(id, agent, path, content, created_at, updated_at)
                VALUES ('frag-1', 'alpha', 'fragments/old.md', 'Historical apricot note',
                        '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                """
            )
        legacy.chmod(0o600)
        migrated = json.loads(
            run(binary, env, "--db", str(legacy), "--agent", "alpha", "search", "apricot", "--bm25-only", "--json")
        )
        assert [(r["agent"], r["path"]) for r in migrated] == [("alpha", "fragments/old.md")]
        with closing(sqlite3.connect(legacy)) as db:
            meta = dict(db.execute("SELECT key, value FROM memory_meta").fetchall())
            assert meta["schema_version"] == "12"
            assert meta["fts_initialized"] == "1"


if __name__ == "__main__":
    test_default_path_and_migration(sys.argv[1])
