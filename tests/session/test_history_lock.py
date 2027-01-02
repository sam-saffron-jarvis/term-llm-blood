#!/usr/bin/env python3
"""Session store lock regression: python3 -B tests/session/test_history_lock.py ./term-llm.

Seed a temporary opt-in session database with a real offline ask process, then
hold a SQLite write lock from Python using only BEGIN IMMEDIATE (no DML and no
journal).  The locked ask must still complete its single inference, print only
its normal answer, emit one bounded storage warning, and leave the prior rows
unchanged.  After releasing the lock, a later ask must append successfully.
"""

import sqlite3
import sys
import tempfile
from pathlib import Path

from ask_driver import Ask


SEED_Q = "Seed lock question."
SEED_A = "Seed lock answer."
LOCKED_Q = "Locked lock question."
LOCKED_A = "Locked lock answer."
APPEND_Q = "Append lock question."
APPEND_A = "Append lock answer."

SIDECARS = ("-journal", "-wal", "-shm")
MAX_WARNING_BYTES = 512

SESSION_COLUMNS = "number, id, mode, provider, model, created_at, updated_at"
TURN_COLUMNS = "session_number, seq, model, user_text, assistant_text, tools_json"


def assert_no_sidecars(db):
    for suffix in SIDECARS:
        assert not Path(f"{db}{suffix}").exists(), f"unexpected sidecar {suffix}"


def run_ask(db, question, answer):
    """Run one real offline native ask with explicit session opt-in."""
    with Ask(
        args=["--session-db", str(db)],
        turns=[[answer]],
        question=question,
        start=0,
        gap=0,
    ) as ask:
        code = ask.finish(timeout=15)
        return code, ask.stdout, ask.stderr, len(ask.requests)


def snapshot(db):
    """Read the canonical Go v87 tables without touching the writer lock path."""
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=0)
    try:
        sessions = conn.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions ORDER BY number"
        ).fetchall()
        turns = conn.execute(
            "SELECT s.number, u.sequence / 2 + 1, s.model, u.text_content, "
            "a.text_content, coalesce(mt.value, '[]') "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1) "
            "ORDER BY s.number, u.sequence"
        ).fetchall()
    finally:
        conn.close()
    return sessions, turns


def check_warning(stderr, db):
    lines = [line for line in stderr.splitlines() if line.strip()]
    assert len(lines) == 1, stderr
    warning = lines[0]
    assert warning.startswith(b"warning: session "), warning
    assert len(warning) <= MAX_WARNING_BYTES, warning
    assert str(db).encode() not in warning, warning
    lowered = warning.lower()
    assert b"database is locked" not in lowered, warning
    assert b"sqlite_busy" not in lowered, warning
    assert b"sqlite" not in lowered, warning
    return warning


def main():
    if len(sys.argv) < 2:
        raise SystemExit(f"usage: {sys.argv[0]} ./term-llm")

    with tempfile.TemporaryDirectory(prefix="lock-") as work:
        db = Path(work) / "sessions.db"
        assert not db.exists()
        assert_no_sidecars(db)

        # Seed through an actual ask, not by writing the database directly.
        code, out, err, requests = run_ask(db, SEED_Q, SEED_A)
        assert code == 0, (code, out, err)
        assert requests == 1, requests
        assert out == f"{SEED_A}\n\n".encode(), out
        assert err == b"", err
        assert db.is_file(), db
        assert_no_sidecars(db)

        sessions, turns = snapshot(db)
        assert len(sessions) == 1 and len(turns) == 1, (sessions, turns)
        assert turns[0][3] == SEED_Q and turns[0][4] == SEED_A, turns
        seeded = (sessions, turns)

        # BEGIN IMMEDIATE takes SQLite's write lock synchronously.
        lock = sqlite3.connect(str(db), timeout=0.0, isolation_level=None)
        try:
            lock.execute("BEGIN IMMEDIATE")
            assert lock.in_transaction

            code, out, err, requests = run_ask(db, LOCKED_Q, LOCKED_A)
            assert code == 0, (code, out, err)
            assert requests == 1, requests
            assert out == f"{LOCKED_A}\n\n".encode(), out
            check_warning(err, db)

            # The failed save must not change or add any row.
            assert snapshot(db) == seeded, (snapshot(db), seeded)
        finally:
            if lock.in_transaction:
                lock.execute("ROLLBACK")
            lock.close()

        assert_no_sidecars(db)
        assert snapshot(db) == seeded

        # A later ask after release must append normally with no warning.
        code, out, err, requests = run_ask(db, APPEND_Q, APPEND_A)
        assert code == 0, (code, out, err)
        assert requests == 1, requests
        assert out == f"{APPEND_A}\n\n".encode(), out
        assert err == b"", err
        assert_no_sidecars(db)

        sessions_after, turns_after = snapshot(db)
        assert len(sessions_after) == 2 and len(turns_after) == 2, (
            sessions_after,
            turns_after,
        )
        assert sessions_after[0] == sessions[0], (sessions_after, sessions)
        assert turns_after[0] == turns[0], (turns_after, turns)
        assert sessions_after[1][0] > sessions[0][0], sessions_after
        assert sessions_after[1][1] != sessions[0][1], sessions_after
        assert turns_after[1][1] == 1, turns_after
        assert turns_after[1][3] == APPEND_Q and turns_after[1][4] == APPEND_A, turns_after


if __name__ == "__main__":
    main()
    print("OK: locked opt-in ask warns, preserves prior sessions, and later append works")
