#!/usr/bin/env python3
"""Failed opt-in asks never create or append session history:
python3 -B tests/session/test_history_failed_ask.py ./term-llm."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from contextlib import closing

from ask_driver import Ask


PARTIAL = "Partial streamed answer that must not be persisted."
LATE = "Late streamed suffix after the deadline."
FAILED_QUESTION = "A failed streaming ask must not be stored."

SAVED_QUESTION = "Remember this completed baseline question."
SAVED_ANSWER = "The baseline answer was committed once."

STALL_SECONDS = 3.0
TIMEOUT_WAIT_SECONDS = 3.0
SIDECARS = ("-journal", "-wal", "-shm")

DONE = b"data: [DONE]\n\n"
KEEPALIVE = b": keepalive\n\n"
MALFORMED = b"data: {invalid}\n\n"

SESSION_COLUMNS = "number, id, mode, provider, model, created_at, updated_at"
TURN_COLUMNS = "session_number, seq, model, user_text, assistant_text, tools_json"


@dataclass(frozen=True)
class FailureCase:
    name: str
    args: tuple
    turns: tuple
    error_term: str
    framing: str = "chunked"
    gap: float = 0.0
    finish_timeout: float = 8.0
    absent_text: tuple = ()


CASES = (
    FailureCase(
        name="timeout",
        args=("--timeout", "1200ms"),
        turns=((PARTIAL, LATE),),
        error_term="timeout",
        gap=STALL_SECONDS,
        finish_timeout=TIMEOUT_WAIT_SECONDS,
        absent_text=(LATE,),
    ),
    FailureCase(
        name="incomplete",
        args=(),
        turns=((PARTIAL, KEEPALIVE),),
        error_term="incomplete",
        framing="close",
    ),
    FailureCase(
        name="malformed",
        args=(),
        turns=((PARTIAL, MALFORMED, DONE),),
        error_term="malformed",
    ),
)


def db_state(path):
    st = os.lstat(path)
    return (
        stat.S_ISREG(st.st_mode),
        stat.S_IMODE(st.st_mode),
        st.st_ino,
        st.st_nlink,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


class FailedAskSessions(unittest.TestCase):
    maxDiff = None

    def assert_no_sidecars(self, db, phase):
        for suffix in SIDECARS:
            path = Path(f"{db}{suffix}")
            self.assertFalse(
                os.path.lexists(path),
                f"{phase}: failed ask left sidecar {path.name}",
            )

    def assert_no_store(self, db, phase):
        for suffix in ("", *SIDECARS):
            path = Path(f"{db}{suffix}")
            self.assertFalse(
                os.path.lexists(path),
                f"{phase}: failed ask created {path.name}",
            )

    def snapshot(self, db):
        uri = f"{db.resolve().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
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
        return sessions, turns

    def run_failure(self, db, case):
        args = ["--json", "--session-db", str(db), *case.args]
        with Ask(
            args=args,
            turns=case.turns,
            question=FAILED_QUESTION,
            framing=case.framing,
            start=0,
            gap=case.gap,
        ) as ask:
            status = ask.finish(timeout=case.finish_timeout)
            self.assertGreater(
                status,
                0,
                (case.name, ask.stdout, ask.stderr),
            )
            self.assertEqual(
                len(ask.requests),
                1,
                (case.name, "failed ask retried or skipped the provider request"),
            )
            for text in case.absent_text:
                self.assertNotIn(
                    text.encode(),
                    ask.stdout,
                    (case.name, "late stream text arrived before failure", text),
                )

            events = [json.loads(line) for line in ask.stdout.splitlines()]
            self.assertTrue(events, (case.name, ask.stdout, ask.stderr))
            kinds = [event["type"] for event in events]
            self.assertEqual(kinds[0], "session.started", (case.name, events))
            # A JSON failure still ends with the terminal stats/done envelope;
            # only the nonzero status and error event identify the failed ask.
            self.assertEqual(kinds[-2:], ["stats", "done"], (case.name, events))
            self.assertIn("text.delta", kinds, (case.name, events))
            self.assertIn("error", kinds, (case.name, events))
            partial = "".join(
                event["text"]
                for event in events
                if event["type"] == "text.delta"
            )
            self.assertEqual(partial, PARTIAL, (case.name, events))
            errors = [
                event["message"]
                for event in events
                if event["type"] == "error"
            ]
            self.assertEqual(len(errors), 1, (case.name, events))
            self.assertIn(
                case.error_term,
                errors[0].lower(),
                (case.name, errors),
            )

    def seed(self, db):
        with Ask(
            args=["--session-db", str(db)],
            turns=[[SAVED_ANSWER]],
            question=SAVED_QUESTION,
            start=0,
            gap=0,
        ) as ask:
            self.assertEqual(
                ask.finish(timeout=10),
                0,
                (ask.stdout, ask.stderr),
            )
            self.assertEqual(ask.stdout, f"{SAVED_ANSWER}\n\n".encode(), ask.stdout)
            self.assertEqual(ask.stderr, b"", ask.stderr)
            self.assertEqual(len(ask.requests), 1, ask.requests)
        self.assertTrue(db.is_file(), "completed opt-in ask did not create its DB")
        self.assert_no_sidecars(db, "seed")
        seeded = self.snapshot(db)
        sessions, turns = seeded
        self.assertEqual(len(sessions), 1, seeded)
        self.assertEqual(len(turns), 1, seeded)
        self.assertEqual(turns[0][3], SAVED_QUESTION, turns)
        self.assertEqual(turns[0][4], SAVED_ANSWER, turns)
        return seeded

    def test_failed_ask_creates_no_file_on_fresh_path(self):
        with tempfile.TemporaryDirectory(prefix="failed-fresh-") as work:
            root = Path(work)
            for case in CASES:
                with self.subTest(case=case.name):
                    db = root / f"{case.name}.db"
                    self.assert_no_store(db, f"{case.name} before")
                    self.run_failure(db, case)
                    self.assert_no_store(db, case.name)
                    self.assertEqual(
                        list(root.iterdir()),
                        [],
                        f"{case.name}: failed ask created unexpected files",
                    )

    def test_failed_ask_preserves_previous_committed_pair(self):
        with tempfile.TemporaryDirectory(prefix="failed-existing-") as work:
            db = Path(work) / "sessions.db"
            seeded = self.seed(db)
            before_bytes = db.read_bytes()
            before_state = db_state(db)
            self.assertNotIn(PARTIAL.encode(), before_bytes)
            self.assertNotIn(FAILED_QUESTION.encode(), before_bytes)

            for case in CASES:
                with self.subTest(case=case.name):
                    self.run_failure(db, case)
                    self.assertEqual(
                        db.read_bytes(),
                        before_bytes,
                        f"{case.name}: failed ask changed database bytes",
                    )
                    self.assertEqual(
                        db_state(db),
                        before_state,
                        f"{case.name}: failed ask changed database metadata",
                    )
                    self.assert_no_sidecars(db, case.name)
                    self.assertEqual(
                        self.snapshot(db),
                        seeded,
                        f"{case.name}: failed ask changed the committed pair",
                    )
                    self.assert_no_sidecars(db, f"{case.name} after read")
                    current = db.read_bytes()
                    self.assertNotIn(PARTIAL.encode(), current)
                    self.assertNotIn(FAILED_QUESTION.encode(), current)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Leave argv[1] in place for ask_driver until unittest has finished.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
