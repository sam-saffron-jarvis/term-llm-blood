#!/usr/bin/env python3
"""Ask resume by full ID: python3 -B tests/session/test_resume_ask_resume.py ./term-llm.

Seeds two completed ask transcripts through the native executable, then resumes
the older session by full ID. The captured loopback Responses request must hold
only the current launch system once, the older session's visible dialogue in
order, and the new prompt. A successful append keeps the same session row and
adds only its next turn.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import unittest
from contextlib import closing

from chatgpt_driver import GPT


DB_NAME = "ask-resume.sqlite3"
SESSION_ROW = r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"

SEED_SYSTEM = "Synthetic seed system 0f74: never replay this instruction."
CURRENT_SYSTEM = "Synthetic current system 6b2e: keep only the visible dialogue."
OLD_QUESTION = "Synthetic older question 41a7: what opened the gate?"
OLD_ANSWER = "Synthetic older answer 41a7: the brass gate opened."
NEWER_QUESTION = "Synthetic newer question 82c3: what rang?"
NEWER_ANSWER = "Synthetic newer answer 82c3: the silver bell rang."
NEW_PROMPT = "Synthetic follow-up 95d1: what happened after the gate?"
RESUME_ANSWER = "Synthetic resumed answer 95d1: the gate remained open."


class AskResumeTest(unittest.TestCase):
    maxDiff = None

    def read_sessions(self, fixture: GPT, *args: str) -> str:
        traffic = (fixture.gets, len(fixture.requests), len(fixture.headers))
        result = fixture.run("--session-db", DB_NAME, "sessions", *args)
        self.assertEqual(result.returncode, 0, (args, result.returncode, result.stderr))
        self.assertEqual(result.stderr, b"", (args, result.stderr))
        self.assertEqual(
            (fixture.gets, len(fixture.requests), len(fixture.headers)),
            traffic,
            f"sessions {args} contacted the provider",
        )
        return result.stdout.decode("utf-8")

    def show_json(self, fixture: GPT, selector: str) -> dict:
        return json.loads(self.read_sessions(fixture, "show", "--json", selector))

    def db_rows(self, db) -> tuple[list[tuple], list[tuple]]:
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
            sessions = conn.execute(
                "SELECT number,id,mode,provider,model,created_at "
                "FROM sessions ORDER BY number"
            ).fetchall()
            turns = conn.execute(
                "SELECT s.number,u.sequence/2+1,u.text_content,a.text_content "
                "FROM sessions s "
                "JOIN messages u ON u.session_id=s.id AND u.role='user' "
                "JOIN messages a ON a.session_id=s.id AND a.sequence=u.sequence+1 AND a.role='assistant' "
                "ORDER BY s.number,u.sequence"
            ).fetchall()
        return sessions, turns

    def test_older_full_id_resume_replays_only_visible_dialogue_and_appends(self) -> None:
        with GPT() as fixture:
            fixture.turns = [OLD_ANSWER, NEWER_ANSWER, RESUME_ANSWER]
            db = fixture.root / DB_NAME

            # First completed ask creates the older transcript.
            first = fixture.run(
                "ask",
                "--session-db",
                DB_NAME,
                "--system-message",
                SEED_SYSTEM,
                OLD_QUESTION,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(first.stdout, (OLD_ANSWER + "\n\n").encode())
            self.assertEqual(first.stderr, b"")
            self.assertEqual(len(fixture.requests), 1)
            first_wire = json.dumps(fixture.requests[0], ensure_ascii=False)
            self.assertIn(SEED_SYSTEM, first_wire)
            self.assertIn(OLD_QUESTION, first_wire)

            older_rows = re.findall(SESSION_ROW, self.read_sessions(fixture, "list"))
            self.assertEqual(len(older_rows), 1, older_rows)
            older_number, older_id = older_rows[0]
            self.assertEqual(older_number, "1")

            # Second completed ask creates a distinct newer transcript.
            second = fixture.run(
                "ask",
                "--session-db",
                DB_NAME,
                "--system-message",
                SEED_SYSTEM,
                NEWER_QUESTION,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(second.stdout, (NEWER_ANSWER + "\n\n").encode())
            self.assertEqual(second.stderr, b"")
            self.assertEqual(len(fixture.requests), 2)

            both_rows = re.findall(SESSION_ROW, self.read_sessions(fixture, "list"))
            self.assertEqual(len(both_rows), 2, both_rows)
            by_number = {number: session_id for number, session_id in both_rows}
            self.assertEqual(sorted(by_number), ["1", "2"])
            self.assertEqual(by_number["1"], older_id)
            newer_id = by_number["2"]
            self.assertNotEqual(newer_id, older_id)

            detail_before = self.show_json(fixture, older_id)
            metadata_before = detail_before["session"]
            self.assertEqual(metadata_before["number"], 1)
            self.assertEqual(metadata_before["id"], older_id)
            self.assertEqual(metadata_before["mode"], "ask")
            self.assertEqual(metadata_before["provider"], "chatgpt")
            self.assertEqual(metadata_before["user_turns"], 1)
            self.assertEqual(metadata_before["status"], "complete")
            self.assertEqual(
                [
                    (m["role"], m["sequence"], m["turn_index"], m["text_content"], m["parts"])
                    for m in detail_before["messages"]
                ],
                [
                    ("user", 0, 1, OLD_QUESTION, []),
                    ("assistant", 1, 1, OLD_ANSWER, []),
                ],
            )

            sessions_before, turns_before = self.db_rows(db)
            self.assertEqual(len(sessions_before), 2)
            self.assertEqual(
                [(row[0], row[2], row[3]) for row in sessions_before],
                [(1, "ask", "chatgpt"), (2, "ask", "chatgpt")],
            )
            self.assertEqual(
                turns_before,
                [
                    (1, 1, OLD_QUESTION, OLD_ANSWER),
                    (2, 1, NEWER_QUESTION, NEWER_ANSWER),
                ],
            )

            # Resume the older transcript explicitly by its full ID.
            resumed = fixture.run(
                "ask",
                "--session-db",
                DB_NAME,
                f"--resume={older_id}",
                "--system-message",
                CURRENT_SYSTEM,
                NEW_PROMPT,
            )
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(resumed.stdout, (RESUME_ANSWER + "\n\n").encode())
            self.assertEqual(resumed.stderr, b"")
            self.assertEqual(len(fixture.requests), 3, "resume must issue one model request")

            body = fixture.requests[2]
            wire = json.dumps(body, ensure_ascii=False)
            self.assertIs(body.get("stream"), True)
            self.assertNotIn(CURRENT_SYSTEM, body.get("instructions") or "")
            self.assertEqual(
                [
                    (item.get("type"), item.get("role"), item.get("content"))
                    for item in body.get("input", [])
                ],
                [
                    ("message", "developer", CURRENT_SYSTEM),
                    ("message", "user", OLD_QUESTION),
                    ("message", "assistant", OLD_ANSWER),
                    ("message", "user", NEW_PROMPT),
                ],
            )
            for marker in (CURRENT_SYSTEM, OLD_QUESTION, OLD_ANSWER, NEW_PROMPT):
                self.assertEqual(wire.count(marker), 1, marker)
            for absent in (SEED_SYSTEM, NEWER_QUESTION, NEWER_ANSWER):
                self.assertNotIn(absent, wire)

            # The append keeps both session rows and identities; only the older
            # transcript gains its next ordered turn.
            after_rows = re.findall(SESSION_ROW, self.read_sessions(fixture, "list"))
            self.assertEqual(len(after_rows), 2, after_rows)
            self.assertEqual(
                {number: session_id for number, session_id in after_rows},
                {"1": older_id, "2": newer_id},
            )

            detail_after = self.show_json(fixture, older_id)
            metadata_after = detail_after["session"]
            for field in ("number", "id", "mode", "provider", "model", "created_at"):
                self.assertEqual(metadata_after[field], metadata_before[field], field)
            self.assertEqual(metadata_after["user_turns"], 2)
            self.assertEqual(metadata_after["status"], "complete")
            self.assertEqual(
                [
                    (m["role"], m["sequence"], m["turn_index"], m["text_content"], m["parts"])
                    for m in detail_after["messages"]
                ],
                [
                    ("user", 0, 1, OLD_QUESTION, []),
                    ("assistant", 1, 1, OLD_ANSWER, []),
                    ("user", 2, 2, NEW_PROMPT, []),
                    ("assistant", 3, 2, RESUME_ANSWER, []),
                ],
            )

            newer_after = self.show_json(fixture, newer_id)
            self.assertEqual(newer_after["session"]["user_turns"], 1)
            self.assertEqual(
                [(m["role"], m["text_content"]) for m in newer_after["messages"]],
                [("user", NEWER_QUESTION), ("assistant", NEWER_ANSWER)],
            )

            sessions_after, turns_after = self.db_rows(db)
            self.assertEqual(sessions_after, sessions_before, "resume added or changed a session row")
            self.assertEqual(
                turns_after,
                [
                    (1, 1, OLD_QUESTION, OLD_ANSWER),
                    (1, 2, NEW_PROMPT, RESUME_ANSWER),
                    (2, 1, NEWER_QUESTION, NEWER_ANSWER),
                ],
            )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
