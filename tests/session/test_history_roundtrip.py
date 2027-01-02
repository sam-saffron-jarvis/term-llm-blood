#!/usr/bin/env python3
"""Native ask history across processes: python3 -B tests/session/test_history_roundtrip.py ./term-llm."""

import json
import re
import sqlite3
import sys
import unittest
from contextlib import closing

from chatgpt_driver import GPT


QUESTION = "What did the synthetic orchard report?"
REPLY = "The orchard reported seven ripe pears."
SESSION_ROW = r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"


class AskHistoryRoundTrip(unittest.TestCase):
    def test_hidden_provider_data_is_not_persisted(self):
        reasoning = "synthetic-summary-only-canary"
        opaque = "synthetic-opaque-reasoning-canary"
        system = "synthetic-system-thought-canary"
        with GPT() as fixture:
            fixture.turns = [[
                {"type": "response.output_item.added", "output_index": 1,
                 "item": {"type": "reasoning", "id": "rs_fixture", "summary": []}},
                {"type": "response.reasoning_summary_text.delta", "output_index": 1,
                 "summary_index": 0, "delta": reasoning},
                {"type": "response.output_text.delta", "output_index": 0, "delta": REPLY},
                {"type": "response.output_item.done", "output_index": 1,
                 "item": {"type": "reasoning", "id": "rs_fixture", "encrypted_content": opaque,
                          "summary": [{"type": "summary_text", "text": reasoning}]}},
                {"type": "response.completed", "response": {"id": "resp_fixture",
                 "status": "completed", "usage": {"input_tokens": 2, "output_tokens": 3}}},
            ]]
            db = fixture.root / "visible.db"
            saved = fixture.run("ask", "--session-db", db, "-m", system, QUESTION)
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stdout, (REPLY + "\n\n").encode())
            self.assertEqual(len(fixture.requests), 1)
            self.assertIn(system, json.dumps(fixture.requests[0]))
            shown = fixture.run("--session-db", db, "sessions", "show", "--json", "#1")
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertEqual([(m["role"], m["text_content"]) for m in json.loads(shown.stdout)["messages"]],
                             [("user", QUESTION), ("assistant", REPLY)])
            for marker in (reasoning, opaque, system, fixture.token):
                self.assertNotIn(marker.encode(), db.read_bytes())
                self.assertNotIn(marker.encode(), shown.stdout)

    def test_redaction_changes_storage_not_the_visible_response(self):
        with GPT() as fixture:
            question = 'Synthetic settings: {"api_key": "question-canary"}'
            answer = 'A synthetic link: https://example.invalid/reply-canary'
            fixture.turns = [answer]
            db = fixture.root / "redaction.db"
            saved = fixture.run("ask", "--session-db", db, question)
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stderr, b"")
            self.assertEqual(saved.stdout, (answer + "\n\n").encode())
            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT u.text_content, a.text_content FROM messages u "
                        "JOIN messages a ON a.session_id=u.session_id AND a.sequence=u.sequence+1 "
                        "WHERE u.role='user' AND a.role='assistant'"
                    ).fetchall(),
                    [("[redacted]", "[redacted]")],
                )
            for secret in ("question-canary", "reply-canary"):
                self.assertNotIn(secret.encode(), db.read_bytes())
                missing = fixture.run("sessions", "--session-db", db, "search", secret)
                self.assertEqual(missing.returncode, 0, missing.stderr)
                self.assertEqual(missing.stdout, b"No results found.\n")
            self.assertEqual(len(fixture.requests), 1)

    def test_oversized_store_is_rejected_without_a_write(self):
        with GPT() as fixture:
            fixture.turns = [REPLY, REPLY]
            db = fixture.root / "large.db"
            seeded = fixture.run("ask", "--session-db", db, QUESTION)
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            original = db.read_bytes()
            # Sparse extension of a real Go v87 database past the 4 GiB safety cap.
            with db.open("r+b") as file:
                file.truncate(4 * 1024 * 1024 * 1024 + 1)
            before = db.stat()
            for query in (("list",), ("show", "#1"), ("search", "pears")):
                result = fixture.run("--session-db", db, "sessions", *query)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"session storage unavailable", result.stderr)
            saved = fixture.run("ask", "--session-db", db, QUESTION)
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stdout, seeded.stdout)
            self.assertIn(b"warning: session", saved.stderr)
            self.assertEqual(len(fixture.requests), 2)
            after = db.stat()
            self.assertEqual((after.st_ino, after.st_size, after.st_mtime_ns),
                             (before.st_ino, before.st_size, before.st_mtime_ns))
            with db.open("rb") as file:
                self.assertEqual(file.read(len(original)), original)
            for suffix in ("-journal", "-wal", "-shm"):
                self.assertFalse(db.with_name(db.name + suffix).exists())

    def test_completed_ask_is_readable_by_fresh_processes(self):
        with GPT() as fixture:
            fixture.env.update({
                f"XDG_{kind.upper()}_HOME": str(fixture.root / f".{kind}")
                for kind in ("data", "cache", "state")
            })
            fixture.turns = [REPLY, REPLY]
            db = fixture.root / "history.db"

            baseline = fixture.run("ask", QUESTION)
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            self.assertIn(REPLY.encode(), baseline.stdout)

            saved = fixture.run("ask", "--session-db", db, QUESTION)
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stdout, baseline.stdout)
            self.assertEqual(len(fixture.requests), 2, "expected one completion per ask")
            self.assertIn(QUESTION, json.dumps(fixture.requests[-1]["input"]))
            self.assertTrue(db.is_file(), "completed opt-in ask did not create the DB")

            provider_traffic = (fixture.gets, len(fixture.headers))

            def read(*args):
                # GPT.run starts a new subprocess and waits for it to exit.
                result = fixture.run("--session-db", db, "sessions", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((fixture.gets, len(fixture.headers)), provider_traffic,
                                 f"sessions {args[0]} contacted the provider")
                return result.stdout.decode("utf-8")

            listing = read("list")
            self.assertIn("ask", listing)
            self.assertIn("chatgpt", listing)
            rows = re.findall(SESSION_ROW, listing)
            self.assertEqual(len(rows), 1, listing)
            number, session_id = rows[0]

            shown = read("show", session_id)
            self.assertIn(f"Session: {session_id}", shown)
            self.assertIn(f"user: {QUESTION}", shown)
            self.assertIn(f"assistant: {REPLY}", shown)

            detail = json.loads(read("show", "--json", f"#{number}"))
            metadata = detail["session"]
            self.assertEqual(metadata["id"], session_id)
            self.assertEqual(metadata["number"], int(number))
            self.assertEqual(metadata["mode"], "ask")
            self.assertEqual(metadata["provider"], "chatgpt")
            self.assertEqual(metadata["status"], "complete")
            self.assertEqual(metadata["user_turns"], 1)
            self.assertEqual(
                [(m["role"], m["sequence"], m["turn_index"], m["text_content"], m["parts"])
                 for m in detail["messages"]],
                [("user", 0, 1, QUESTION, []), ("assistant", 1, 1, REPLY, [])],
            )

            matches = read("search", "ripe", "pears")
            self.assertEqual(re.findall(SESSION_ROW, matches), [(number, session_id)], matches)
            self.assertIn("ripe pears", matches)

            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
                self.assertEqual(conn.execute("PRAGMA application_id").fetchone(), (0,))
                self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone(), (87,))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
