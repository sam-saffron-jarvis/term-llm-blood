#!/usr/bin/env python3
"""Failed /save must roll back the v1 naming migration.

Run with: python3 -B tests/chat/test_session_save_rollback.py ./term-llm

A real chat process saves one exchange into a private v1 database. While that
process still holds the old session ID, the test changes the persisted ID to a
different valid fixture ID. The resulting stale-ID /save must report an error
without upgrading the schema, creating blood_session_names, or altering any
session/turn values. A newly started chat resumed by the persisted ID can then
rename that same session successfully and expose the name through the CLI.
"""

import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing

from chat_driver import Chat


APPLICATION_ID = 0
GO_SCHEMA_VERSION = 87
ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{16}")
PROMPT = "Record the rollback orchard row"
REPLY = "Rollback orchard row preserved — café"
BAD_NAME_ARGS = "Rollback Must Fail"
GOOD_NAME = "recovered-rollback"
GOOD_NAME_ARGS = "recovered-rollback"


def read_snapshot(db):
    """Read every semantic part of the database through a read-only connection."""
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        application_id = conn.execute("PRAGMA application_id").fetchone()[0]
        schema_version = int(
            conn.execute("SELECT version FROM schema_version").fetchone()[0]
        )
        schema = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        sessions = conn.execute(
            "SELECT number, id, mode, provider, model, created_at, updated_at "
            "FROM sessions ORDER BY number"
        ).fetchall()
        turns = conn.execute(
            "SELECT s.number, u.sequence / 2 + 1, s.model, u.text_content, a.text_content, "
            "coalesce(mt.value, '[]') "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1) "
            "ORDER BY s.number, u.sequence"
        ).fetchall()
        turn_bytes = conn.execute(
            "SELECT s.number, u.sequence / 2 + 1, hex(CAST(s.model AS BLOB)), "
            "hex(CAST(u.text_content AS BLOB)), hex(CAST(a.text_content AS BLOB)), "
            "hex(CAST(coalesce(mt.value, '[]') AS BLOB)) "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1) "
            "ORDER BY s.number, u.sequence"
        ).fetchall()
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
    return {
        "application_id": application_id,
        "schema_version": schema_version,
        "schema": schema,
        "sessions": sessions,
        "turns": turns,
        "turn_bytes": turn_bytes,
        "integrity": integrity,
    }


def read_names(db):
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        return conn.execute(
            "SELECT number, name FROM sessions WHERE coalesce(name, '') <> '' ORDER BY number"
        ).fetchall()


def assert_no_sidecars(db):
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        assert not sidecar.exists(), (db, "unexpected SQLite sidecar", sidecar)


def assert_canonical_store(db, snapshot):
    info = db.lstat()
    assert stat.S_ISREG(info.st_mode), info
    assert stat.S_IMODE(info.st_mode) == 0o600, oct(stat.S_IMODE(info.st_mode))
    assert info.st_uid == os.geteuid() and info.st_nlink == 1, info
    assert snapshot["application_id"] == APPLICATION_ID, snapshot
    assert snapshot["schema_version"] == GO_SCHEMA_VERSION, snapshot
    assert not any(name.startswith("blood_") for _, name, _, _ in snapshot["schema"]), snapshot["schema"]
    assert snapshot["integrity"] == [("ok",)], snapshot["integrity"]


def alternate_id(old_id):
    assert ID_RE.fullmatch(old_id), old_id
    # Keep the complete valid fixture shape while changing the persisted ID.
    last = "0" if old_id[-1] != "0" else "1"
    candidate = old_id[:-1] + last
    assert candidate != old_id and ID_RE.fullmatch(candidate), (old_id, candidate)
    return candidate


def cli_env(root):
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


def run_sessions(binary, root, db, *args):
    result = subprocess.run(
        [str(binary), "--session-db", str(db), "sessions", *args],
        cwd=str(root),
        env=cli_env(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=8,
    )
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert result.stderr == b"", (args, result.stderr)
    return result.stdout.decode("utf-8")


def assert_unchanged_rows(after, before, label):
    assert after["application_id"] == before["application_id"], (label, after, before)
    assert after["schema_version"] == before["schema_version"] == GO_SCHEMA_VERSION, (
        label, before["schema_version"], after["schema_version"])
    assert after["schema"] == before["schema"], (label, after["schema"], before["schema"])
    assert after["sessions"] == before["sessions"], (
        label, after["sessions"], before["sessions"])
    assert after["turns"] == before["turns"], (label, after["turns"], before["turns"])
    assert after["turn_bytes"] == before["turn_bytes"], (
        label, after["turn_bytes"], before["turn_bytes"])
    assert after["integrity"] == [("ok",)], (label, after["integrity"])


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="save-rollback-") as temp:
        root = Path(temp)
        db = root / "rollback.db"

        with Chat(args=("--session-db", str(db)), turns=[[REPLY]], gap=0) as chat:
            chat.send(PROMPT + "\r")
            chat.expect(REPLY, timeout=8)
            # The idle footer is painted only after the completed exchange is saved.
            chat.expect_idle(timeout=8)
            assert len(chat.requests) == 1, chat.requests
            assert db.is_file(), "chat did not create the opted-in session database"
            assert_no_sidecars(db)

            initial = read_snapshot(db)
            assert_canonical_store(db, initial)
            assert len(initial["sessions"]) == 1, initial["sessions"]
            session = initial["sessions"][0]
            assert session[0] == 1 and session[2:5] == ("chat", "ollama", "fixture"), session
            old_id = session[1]
            assert len(initial["turns"]) == 1, initial["turns"]
            assert initial["turns"][0][0:2] == (1, 1), initial["turns"]
            assert initial["turns"][0][2:5] == ("fixture", PROMPT, REPLY), initial["turns"]
            assert initial["turns"][0][5] == "[]", initial["turns"]

            new_id = alternate_id(old_id)
            # Change the persisted ID after chat has opened the old one. The
            # running chat still holds old_id and no longer sees it on disk.
            with closing(sqlite3.connect(str(db))) as conn:
                conn.execute("PRAGMA foreign_keys = OFF")
                with conn:
                    changed = conn.execute(
                        "UPDATE sessions SET id=? WHERE id=?", (new_id, old_id)
                    )
                    assert changed.rowcount == 1, changed.rowcount
                    conn.execute(
                        "UPDATE messages SET session_id=? WHERE session_id=?", (new_id, old_id)
                    )
            assert_no_sidecars(db)

            before_failed = read_snapshot(db)
            assert before_failed["application_id"] == APPLICATION_ID
            assert before_failed["schema_version"] == GO_SCHEMA_VERSION
            assert before_failed["schema"] == initial["schema"]
            assert before_failed["turns"] == initial["turns"]
            assert before_failed["turn_bytes"] == initial["turn_bytes"]
            assert before_failed["sessions"] == [
                (1, new_id, *session[2:])
            ], before_failed["sessions"]

            chat.send(f"/save {BAD_NAME_ARGS}\r")
            chat.expect("Failed to save session: session", timeout=8)
            assert "Saved session as" not in chat.text, chat.text[-900:]
            assert len(chat.requests) == 1, chat.requests

            failed = read_snapshot(db)
            assert_unchanged_rows(failed, before_failed, "failed /save")
            assert all(name != "blood_session_names"
                       for _, name, _, _ in failed["schema"]), failed["schema"]
            assert_no_sidecars(db)

            # Pinned Go stats.go::cmdStats opens a modal. Its active-message
            # count still proves that the failed write left the transcript intact.
            chat.send("/stats\r")
            chat.expect("Chat Stats", timeout=8)
            chat.expect("Current Context / Window Pressure", timeout=8)
            chat.send("\x1b[6~")
            chat.expect("Active messages:    2", timeout=8)
            chat.send("q")
            chat.expect("Type a message", timeout=8)
            assert len(chat.requests) == 1, chat.requests
            assert chat.quit() == 0, chat.text[-900:]

        assert_no_sidecars(db)
        assert read_snapshot(db) == failed, "quit changed the database after failed /save"

        # Resume from the ID that now exists in the store, then rename it.
        with Chat(args=("--session-db", str(db), "--resume=" + new_id),
                  turns=[], gap=0) as chat:
            chat.expect(PROMPT, timeout=8)
            chat.expect(REPLY, timeout=8)
            assert len(chat.requests) == 0, chat.requests
            assert read_snapshot(db) == failed, "resume upgraded or rewrote v1 storage"

            chat.send(f"/save {GOOD_NAME_ARGS}\r")
            chat.expect(f"Saved session as '{GOOD_NAME}'", timeout=8)
            assert "Failed to save session" not in chat.text, chat.text[-900:]
            assert len(chat.requests) == 0, chat.requests

            detail = json.loads(run_sessions(binary, chat.root, db,
                                             "show", "--json", new_id))
            meta = detail["session"]
            assert meta["id"] == new_id and meta["number"] == 1, meta
            assert meta["mode"] == "chat" and meta["provider"] == "ollama", meta
            assert meta["model"] == "fixture" and meta["user_turns"] == 1, meta
            assert meta["name"] == GOOD_NAME, meta
            assert [(m["role"], m["text_content"]) for m in detail["messages"]] == [
                ("user", PROMPT), ("assistant", REPLY)
            ], detail["messages"]

            shown = run_sessions(binary, chat.root, db, "show", new_id)
            assert f"Name: {GOOD_NAME}" in shown, shown
            assert f"Session: {new_id}" in shown, shown
            assert PROMPT in shown and REPLY in shown, shown

            listing = run_sessions(binary, chat.root, db, "list")
            assert new_id in listing and GOOD_NAME in listing, listing
            assert old_id not in listing and BAD_NAME_ARGS not in listing, listing
            assert chat.quit() == 0, chat.text[-900:]

        assert_no_sidecars(db)
        final = read_snapshot(db)
        assert_canonical_store(db, final)
        assert final["schema"] == failed["schema"], final["schema"]

        assert len(final["sessions"]) == 1, final["sessions"]
        old_row, final_row = failed["sessions"][0], final["sessions"][0]
        assert final_row[0:5] == old_row[0:5], (old_row, final_row)
        assert final_row[5] == old_row[5], (old_row, final_row)
        assert final_row[6] >= old_row[6], (old_row, final_row)
        assert final["turns"] == failed["turns"], (final["turns"], failed["turns"])
        assert final["turn_bytes"] == failed["turn_bytes"]
        names = read_names(db)
        assert names == [(1, GOOD_NAME)], names

        print("OK: failed /save leaves store unchanged; resumed /save renames")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
