#!/usr/bin/env python3
"""Session /save under a SQLite write lock: python3 -B tests/chat/test_session_save_lock.py ./term-llm.

Seed one completed chat exchange into a temporary verified v1 store. While a
separate Python connection holds SQLite's RESERVED write lock (BEGIN IMMEDIATE
without any DML), an explicit /save must fail with the bounded storage message
and leave every header field, schema object, row and sidecar untouched. After
the lock is rolled back and closed, waiting must show no automatic retry; the
same PTY must still accept a normal follow-up turn, and a new explicit /save
must upgrade the store and persist the name without duplicating the transcript.
"""

from collections import namedtuple
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from chat_driver import Chat


DB_NAME = "save-lock.db"
SEED_Q = "Seed the lock test session."
SEED_A = "Seed answer recorded before the lock."
FOLLOW_Q = "Continue after the lock failure."
FOLLOW_A = "Follow-up answer after recovery."
BLOCKED_NAME = "blocked-lock-name"
RECOVERED_NAME = "recovered-lock-name"

APP_ID = 0x424C4453
V1 = 1
V2 = 2
SIDECARS = ("-journal", "-wal", "-shm")
MAX_STORE_BYTES = 1 << 20
SNAPSHOT_TIMEOUT = 1.0
RETRY_GRACE = 1.5
STEP_TIMEOUT = 8.0
CLI_TIMEOUT = 6.0

SESSION_COLUMNS = "number, id, mode, provider, model, created_at, updated_at"
TURN_COLUMNS = "session_number, seq, model, user_text, assistant_text, tools_json"

SESSIONS_DDL = (
    "CREATE TABLE blood_sessions(number INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, "
    "mode TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
)
TURNS_DDL = (
    "CREATE TABLE blood_turns(session_number INTEGER NOT NULL REFERENCES blood_sessions(number), "
    "seq INTEGER NOT NULL, model TEXT NOT NULL, user_text TEXT NOT NULL, "
    "assistant_text TEXT NOT NULL, tools_json TEXT NOT NULL, PRIMARY KEY(session_number,seq))"
)
NAMES_DDL = (
    "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY REFERENCES blood_sessions(number), "
    "name TEXT NOT NULL)"
)

SESSION_ID_PATTERN = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{16}")
SAVE_FAILURE = "Failed to save session: session storage unavailable"
SAVE_SUCCESS = f"Saved session as '{RECOVERED_NAME}'."
StoreState = namedtuple(
    "StoreState", "version app_id journal objects sessions turns names"
)


def expected_objects(version):
    objects = {
        ("table", "blood_sessions", "blood_sessions", SESSIONS_DDL),
        ("table", "blood_turns", "blood_turns", TURNS_DDL),
        ("index", "sqlite_autoindex_blood_sessions_1", "blood_sessions", None),
        ("index", "sqlite_autoindex_blood_turns_1", "blood_turns", None),
    }
    if version == V2:
        objects.add(("table", "blood_session_names", "blood_session_names", NAMES_DDL))
    return frozenset(objects)


def snapshot(db, timeout=SNAPSHOT_TIMEOUT):
    """Read the canonical store without creating anything or taking a write lock."""
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        app_id = conn.execute("PRAGMA application_id").fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        objects = frozenset(conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_schema").fetchall())
        sessions = tuple(conn.execute(
            f"SELECT {SESSION_COLUMNS} FROM blood_sessions ORDER BY number").fetchall())
        turns = tuple(conn.execute(
            f"SELECT {TURN_COLUMNS} FROM blood_turns ORDER BY session_number, seq").fetchall())
        has_names = any(
            row[0] == "table" and row[1] == "blood_session_names"
            and row[2] == "blood_session_names"
            for row in objects
        )
        names = None
        if has_names:
            names = tuple(conn.execute(
                "SELECT number, name FROM blood_session_names ORDER BY number").fetchall())
    return StoreState(version, app_id, journal, objects, sessions, turns, names)


def assert_canonical(state, version):
    assert state.version == version, state
    assert state.app_id == APP_ID, state
    assert state.journal == "delete", state
    assert state.objects == expected_objects(version), state.objects
    if version == V1:
        assert state.names is None, state.names
    else:
        assert state.names is not None, state


def assert_no_sidecars(db):
    for suffix in SIDECARS:
        path = Path(str(db) + suffix)
        assert not os.path.lexists(path), f"unexpected SQLite sidecar {suffix}"


def read_store_bytes(db, limit=MAX_STORE_BYTES):
    with open(db, "rb") as stream:
        data = stream.read(limit + 1)
    assert len(data) <= limit, "session store exceeded the bounded test read"
    return data


class WriteLock:
    """Own SQLite's reserved writer lock; always roll back and close the connection."""

    def __init__(self, db, timeout=0.0):
        self._path = str(db)
        self._timeout = timeout
        self._conn = None

    @property
    def held(self):
        return self._conn is not None and self._conn.in_transaction

    def acquire(self):
        assert self._conn is None, "write lock already acquired"
        conn = sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            assert conn.in_transaction, "BEGIN IMMEDIATE did not take the write lock"
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        return self

    def release(self):
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        finally:
            conn.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()
        return False


def isolated_env(root):
    for relative in (".cache", ".local/share", ".local/state", "tmp"):
        (root / relative).mkdir(parents=True, exist_ok=True)
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "XDG_CACHE_HOME": str(root / ".cache"),
        "XDG_DATA_HOME": str(root / ".local/share"),
        "XDG_STATE_HOME": str(root / ".local/state"),
        "TMPDIR": str(root / "tmp"),
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


def sessions_cli(binary, root, db, *args, timeout=CLI_TIMEOUT):
    result = subprocess.run(
        [str(binary), "--session-db", str(db), "sessions", *args],
        cwd=str(root),
        env=isolated_env(root),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    assert result.returncode == 0, (args, result.returncode, result.stderr[-512:])
    assert result.stderr == b"", (args, result.stderr[-512:])
    return result.stdout


def check(binary):
    with Chat(args=("--session-db", DB_NAME), turns=[[SEED_A], [FOLLOW_A]], gap=0) as chat:
        db = chat.root / DB_NAME
        assert not db.exists(), "clean chat created a session database before any saved turn"

        chat.send(SEED_Q + "\r")
        chat.expect(SEED_A, timeout=STEP_TIMEOUT)
        chat.expect_idle(timeout=STEP_TIMEOUT)
        assert len(chat.requests) == 1, chat.requests
        assert db.is_file(), "first saved exchange did not create the session store"
        assert_no_sidecars(db)

        seeded = snapshot(db)
        assert_canonical(seeded, V1)
        assert len(seeded.sessions) == 1 and len(seeded.turns) == 1, seeded
        number, session_id = seeded.sessions[0][0], seeded.sessions[0][1]
        assert number == 1 and SESSION_ID_PATTERN.fullmatch(session_id), seeded.sessions
        assert seeded.sessions[0][2] == "chat", seeded.sessions
        assert seeded.turns[0][3] == SEED_Q and seeded.turns[0][4] == SEED_A, seeded.turns
        seeded_bytes = read_store_bytes(db)
        assert_no_sidecars(db)

        # Hold only the reserved write lock: no DML, so no journal/sidecar appears.
        save_mark = len(chat.text)
        with WriteLock(db) as lock:
            assert lock.held
            assert_no_sidecars(db)

            chat.send(f"/save {BLOCKED_NAME}\r")
            chat.expect(SAVE_FAILURE, timeout=STEP_TIMEOUT)
            chat.read(0.05)
            tail = chat.text[save_mark:]
            assert "Saved session as" not in tail, tail[-500:]
            lowered = tail.lower()
            for leak in ("sqlite", "database is locked", "sqlite_busy", "traceback",
                         str(db), str(chat.root)):
                assert leak.lower() not in lowered, (leak, tail[-500:])
            assert len(chat.requests) == 1, "failed /save reached the provider"

            held = snapshot(db)
            assert held == seeded, ("lock failure left partial metadata", held, seeded)
            assert read_store_bytes(db) == seeded_bytes, "lock failure changed stored bytes"
            assert_no_sidecars(db)
        assert not lock.held, "write locker did not release its transaction"

        # After release, wait a bounded window for any automatic retry.
        deadline = time.monotonic() + RETRY_GRACE
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            chat.read(min(0.1, remaining))
        assert len(chat.requests) == 1, "released lock triggered an inference request"
        assert "Saved session as" not in chat.text[save_mark:], "released lock auto-retried /save"
        assert snapshot(db) == seeded, "no auto retry may alter the store after release"
        assert read_store_bytes(db) == seeded_bytes, "no auto retry may alter stored bytes"
        assert_no_sidecars(db)

        traffic = len(chat.requests)
        shown = json.loads(sessions_cli(binary, chat.root, db, "show", "--json", "#1"))
        assert len(chat.requests) == traffic, "sessions show contacted the provider"
        assert not shown["session"].get("name"), "failed /save leaked a name into show"
        assert shown["session"]["id"] == session_id, shown["session"]
        assert shown["session"]["user_turns"] == 1, shown["session"]
        assert [(m["role"], m["text_content"]) for m in shown["messages"]] == [
            ("user", SEED_Q), ("assistant", SEED_A)], shown["messages"]

        # The same PTY must still accept a normal turn after the failed command.
        chat.send(FOLLOW_Q + "\r")
        chat.expect(FOLLOW_A, timeout=STEP_TIMEOUT)
        chat.expect_idle(timeout=STEP_TIMEOUT)
        assert len(chat.requests) == 2, chat.requests
        wire = json.dumps(chat.requests)
        assert "/save" not in wire and BLOCKED_NAME not in wire, wire[-800:]

        followed = snapshot(db)
        assert_canonical(followed, V1)
        assert len(followed.sessions) == 1 and len(followed.turns) == 2, followed
        assert followed.sessions[0][1] == session_id, followed.sessions
        assert followed.sessions[0][:6] == seeded.sessions[0][:6], (
            followed.sessions, seeded.sessions)
        assert followed.turns[0] == seeded.turns[0], (followed.turns, seeded.turns)
        assert followed.turns[1][3] == FOLLOW_Q and followed.turns[1][4] == FOLLOW_A, followed.turns
        followed_bytes = read_store_bytes(db)
        assert BLOCKED_NAME.encode() not in followed_bytes, "blocked name was stored"
        assert_no_sidecars(db)

        # A new explicit /save after release must succeed and change only metadata.
        chat.send(f"/save {RECOVERED_NAME}\r")
        chat.expect(SAVE_SUCCESS, timeout=STEP_TIMEOUT)
        chat.read(0.05)
        final = snapshot(db)
        assert_canonical(final, V2)
        assert final.names == ((number, RECOVERED_NAME),), final.names
        assert len(final.sessions) == 1, final.sessions
        before_row, after_row = followed.sessions[0], final.sessions[0]
        assert after_row[:6] == before_row[:6], (after_row, before_row)
        assert after_row[6] >= before_row[6], (after_row, before_row)
        assert final.turns == followed.turns, "rename rewrote the stored transcript"
        final_bytes = read_store_bytes(db)
        assert BLOCKED_NAME.encode() not in final_bytes, "blocked name survived rename"
        assert_no_sidecars(db)
        assert len(chat.requests) == 2, "/save must not contact the provider"

        traffic = len(chat.requests)
        detail = json.loads(sessions_cli(binary, chat.root, db, "show", "--json", "#1"))
        assert len(chat.requests) == traffic, "sessions show contacted the provider"
        meta = detail["session"]
        assert meta.get("name") == RECOVERED_NAME, meta
        assert meta["id"] == session_id and meta["number"] == number, meta
        assert meta["user_turns"] == 2, meta
        assert [(m["role"], m["text_content"]) for m in detail["messages"]] == [
            ("user", SEED_Q), ("assistant", SEED_A),
            ("user", FOLLOW_Q), ("assistant", FOLLOW_A)], detail["messages"]
        plain = sessions_cli(binary, chat.root, db, "show", "#1").decode("utf-8")
        assert f"Name: {RECOVERED_NAME}" in plain, plain
        assert BLOCKED_NAME not in plain, plain

        chat.send("/quit\r")
        assert chat.finish(timeout=STEP_TIMEOUT) == 0, chat.text[-600:]
        assert b"\x1b[?1049l" in chat.raw, "terminal alternate screen was not restored"
        assert snapshot(db) == final, "quit changed the persisted store"
        assert_no_sidecars(db)


def main():
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} ./term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    check(binary)


if __name__ == "__main__":
    main()
    print("OK: /save lock failure keeps metadata byte-identical, never retries, and recovers in the TTY")
