#!/usr/bin/env python3
"""Failed resumed turns leave no saved or replayed trace:
python3 -B tests/session/test_resume_failed_turn.py ./term-llm.

Seeds one completed ask turn through the real CLI against the loopback ChatGPT
proxy, resumes that saved transcript into a deterministic provider failure
(HTTP error, failed event, or a partial stream that ends early), and restarts
the resume successfully. Only the completed new turn may append and replay.
"""

from contextlib import closing
import json
import os
import sqlite3
import stat
import sys
import unittest

from chatgpt_driver import GPT


QUESTION = "What did the saved orchard report?"
REPLY = "The orchard reported seven ripe pears."
FAILED_PROMPT = "This resumed question fails and must never be stored."
NEXT_PROMPT = "Continue after the failed resume with one answer."
NEXT_REPLY = "The continued answer was appended exactly once."
PARTIAL = "PARTIAL-RESUMED-ASSISTANT-MUST-NOT-STORE"
CANARY = "BLOOD-RESUMED-ERROR-BODY-CANARY"

SIDECARS = ("-journal", "-wal", "-shm")
SESSION_COLUMNS = "number, id, mode, provider, model, created_at, updated_at"
TURN_COLUMNS = "session_number, seq, model, user_text, assistant_text, tools_json"
ERROR_WORDS = ("error", "fail", "incomplete", "truncated", "complete", "stream")


def db_state(db):
    st = os.lstat(db)
    return (
        stat.S_ISREG(st.st_mode),
        stat.S_IMODE(st.st_mode),
        st.st_ino,
        st.st_nlink,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


def snapshot(db):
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


def failure_turn(fixture, name):
    """Scripted reply for the resumed request that must fail deterministically."""
    if name == "http-500":
        return "UNUSED-HTTP-500-TURN"
    if name == "failed-event":
        return [
            {"type": "response.created",
             "response": {"id": "resp_failed", "status": "in_progress"}},
            {"type": "response.output_text.delta", "delta": PARTIAL},
            {"type": "response.failed",
             "response": {"id": "resp_failed", "status": "failed",
                          "error": {"code": "server_error",
                                    "message": f"{CANARY} {fixture.token}"}}},
        ]
    if name == "truncated-stream":
        return [
            {"type": "response.created",
             "response": {"id": "resp_truncated", "status": "in_progress"}},
            {"type": "response.output_text.delta", "delta": PARTIAL},
        ]
    raise AssertionError(f"unknown failure case {name}")


def message_items(request):
    items = []
    for item in request.get("input", []):
        if isinstance(item, dict) and item.get("type") == "message":
            items.append((item.get("role"), item.get("content")))
    return items


class FailedResumeTurn(unittest.TestCase):
    maxDiff = None

    def assert_no_sidecars(self, db, label):
        for suffix in SIDECARS:
            path = f"{db}{suffix}"
            self.assertFalse(
                os.path.lexists(path),
                (label, "left sidecar", suffix),
            )

    def read_detail(self, fixture, db, selector, label):
        traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))
        result = fixture.run("--session-db", db, "sessions", "show", "--json", selector)
        self.assertEqual(result.returncode, 0, (label, result.stderr))
        self.assertEqual(result.stderr, b"", (label, result.stderr))
        self.assertEqual(
            (fixture.gets, len(fixture.headers), len(fixture.requests)),
            traffic,
            (label, "sessions show contacted the provider"),
        )
        return json.loads(result.stdout)

    def assert_messages(self, detail, expected, label):
        messages = detail["messages"]
        self.assertEqual(
            [(m["role"], m["sequence"], m["turn_index"], m["text_content"], m["parts"])
             for m in messages],
            expected,
            (label, messages),
        )

    def run_case(self, name):
        with GPT() as fixture:
            fixture.env.update({
                f"XDG_{kind.upper()}_HOME": str(fixture.root / f".{kind}")
                for kind in ("data", "cache", "state")
            })
            # On macOS TMPDIR can be reached through the /var symlink; the
            # session store deliberately rejects symlinked path components.
            db = fixture.root.resolve() / f"{name}.db"
            fixture.turns = [REPLY, failure_turn(fixture, name), NEXT_REPLY]

            # 1. A real saved turn seeded through the CLI.
            seeded = fixture.run("ask", "--session-db", db, QUESTION)
            self.assertEqual(seeded.returncode, 0, (name, seeded.stderr))
            self.assertEqual(seeded.stderr, b"", (name, seeded.stderr))
            self.assertEqual(seeded.stdout, (REPLY + "\n\n").encode(), (name, seeded.stdout))
            self.assertEqual(len(fixture.requests), 1, (name, fixture.requests))
            self.assertTrue(db.is_file(), (name, "seed did not create the DB"))
            self.assert_no_sidecars(db, (name, "seed"))
            self.assertEqual(
                message_items(fixture.requests[0]),
                [("developer", "You are a helpful assistant."), ("user", QUESTION)],
                (name, "seed wire request", fixture.requests[0]),
            )

            seeded_sessions, seeded_turns = snapshot(db)
            self.assertEqual(len(seeded_sessions), 1, (name, seeded_sessions))
            self.assertEqual(len(seeded_turns), 1, (name, seeded_turns))
            self.assertEqual(
                (seeded_turns[0][0], seeded_turns[0][1], seeded_turns[0][3], seeded_turns[0][4]),
                (1, 1, QUESTION, REPLY),
                (name, seeded_turns),
            )

            seeded_detail = self.read_detail(fixture, db, "#1", (name, "seed detail"))
            meta = seeded_detail["session"]
            self.assertEqual(meta["number"], 1, (name, meta))
            self.assertEqual(meta["mode"], "ask", (name, meta))
            self.assertEqual(meta["provider"], "chatgpt", (name, meta))
            self.assertEqual(meta["user_turns"], 1, (name, meta))
            self.assertEqual(meta["status"], "complete", (name, meta))
            self.assert_messages(seeded_detail, [
                ("user", 0, 1, QUESTION, []),
                ("assistant", 1, 1, REPLY, []),
            ], (name, "seed"))
            session_id = meta["id"]
            created_at = meta["created_at"]
            model = meta["model"]

            # 2. Resume into a deterministic provider failure.
            before_state = db_state(db)
            before_bytes = db.read_bytes()
            posts = len(fixture.requests)
            gets = fixture.gets
            headers = len(fixture.headers)
            if name == "http-500":
                fixture.status = 500
                # Go resends a 500 unless the server asks it to wait too long.
                fixture.error_headers = {"Retry-After": "3600"}
                fixture.raw = json.dumps({
                    "error": {"message": f"{CANARY} {fixture.token}",
                              "code": "server_error"},
                }).encode("ascii")

            # Tool-enabled redirected asks buffer plain output so the emitted
            # delta cannot leak through depending on TCP packet scheduling.
            fixture.gap = 0.08
            failed = fixture.run("ask", "--session-db", db, "--resume=#1",
                                 "--tools", "read_file", FAILED_PROMPT)
            fixture.gap = 0
            fixture.status = 200
            fixture.raw = None

            self.assertGreater(
                failed.returncode,
                0,
                (name, failed.returncode, failed.stdout, failed.stderr),
            )
            self.assertEqual(
                failed.stdout,
                b"",
                (name, "failed resumed ask wrote stdout", failed.stdout),
            )
            diagnostics = failed.stderr.decode("utf-8", "replace")
            self.assertTrue(diagnostics.strip(), (name, "missing failure diagnostic"))
            self.assertIn("ChatGPT", diagnostics, (name, diagnostics))
            self.assertTrue(
                any(word in diagnostics.lower() for word in ERROR_WORDS),
                (name, diagnostics),
            )
            if name == "http-500":
                self.assertIn("HTTP 500", diagnostics, (name, diagnostics))
            for secret in (CANARY, PARTIAL, fixture.token):
                self.assertNotIn(secret, diagnostics, (name, "leaked", secret))
                self.assertNotIn(
                    secret,
                    failed.stdout.decode("utf-8", "replace"),
                    (name, "leaked on stdout", secret),
                )

            # Exactly one provider POST: no automatic retry or fallback.
            self.assertEqual(
                len(fixture.requests),
                posts + 1,
                (name, "failed resume retried or skipped the provider", fixture.requests),
            )
            self.assertEqual(
                len(fixture.headers),
                headers + 1,
                (name, "failed resume sent unexpected provider requests"),
            )
            self.assertEqual(
                fixture.gets,
                gets + 1,
                (name, "failed resume retried provider discovery"),
            )
            self.assertEqual(
                message_items(fixture.requests[-1]),
                [
                    ("developer", "You are a helpful assistant."),
                    ("user", QUESTION),
                    ("assistant", REPLY),
                    ("user", FAILED_PROMPT),
                ],
                (name, "failed resume wire history", fixture.requests[-1]),
            )

            # The failed prompt and partial assistant never reach saved history.
            self.assertEqual(
                db.read_bytes(),
                before_bytes,
                (name, "failed resume changed database bytes"),
            )
            self.assertEqual(
                db_state(db),
                before_state,
                (name, "failed resume changed database metadata"),
            )
            self.assert_no_sidecars(db, (name, "after failed resume"))
            self.assertEqual(
                snapshot(db),
                (seeded_sessions, seeded_turns),
                (name, "failed resume changed saved history"),
            )
            for text in (FAILED_PROMPT, PARTIAL, CANARY):
                self.assertNotIn(
                    text.encode("utf-8"),
                    db.read_bytes(),
                    (name, "failed resume text reached storage", text),
                )
            unchanged = self.read_detail(fixture, db, session_id, (name, "after failure"))
            self.assertEqual(unchanged["session"]["id"], session_id, (name, unchanged))
            self.assertEqual(unchanged["session"]["user_turns"], 1, (name, unchanged))
            self.assert_messages(unchanged, [
                ("user", 0, 1, QUESTION, []),
                ("assistant", 1, 1, REPLY, []),
            ], (name, "after failure"))

            # 3. Restart the resume (latest) and append exactly one completed turn.
            posts = len(fixture.requests)
            gets = fixture.gets
            headers = len(fixture.headers)
            restarted = fixture.run("ask", "--session-db", db, "--resume", NEXT_PROMPT)
            self.assertEqual(restarted.returncode, 0, (name, restarted.stderr))
            self.assertEqual(restarted.stderr, b"", (name, restarted.stderr))
            self.assertEqual(
                restarted.stdout,
                (NEXT_REPLY + "\n\n").encode(),
                (name, restarted.stdout),
            )
            self.assertEqual(
                len(fixture.requests),
                posts + 1,
                (name, "successful resume retried or skipped the provider", fixture.requests),
            )
            self.assertEqual(
                len(fixture.headers),
                headers + 1,
                (name, "successful resume sent unexpected provider requests"),
            )
            self.assertEqual(
                fixture.gets,
                gets + 1,
                (name, "successful resume retried provider discovery"),
            )
            later_wire = json.dumps(fixture.requests[-1], ensure_ascii=False)
            for forbidden in (FAILED_PROMPT, PARTIAL, CANARY):
                self.assertNotIn(
                    forbidden,
                    later_wire,
                    (name, "failed turn leaked into later wire request", forbidden),
                )
            self.assertEqual(
                message_items(fixture.requests[-1]),
                [
                    ("developer", "You are a helpful assistant."),
                    ("user", QUESTION),
                    ("assistant", REPLY),
                    ("user", NEXT_PROMPT),
                ],
                (name, "successful resume wire history", fixture.requests[-1]),
            )

            self.assert_no_sidecars(db, (name, "after successful resume"))
            stored = db.read_bytes()
            self.assertIn(NEXT_REPLY.encode("utf-8"), stored, name)
            for forbidden in (FAILED_PROMPT, PARTIAL, CANARY):
                self.assertNotIn(
                    forbidden.encode("utf-8"),
                    stored,
                    (name, "failed turn persisted", forbidden),
                )

            final = self.read_detail(fixture, db, "#1", (name, "final detail"))
            final_meta = final["session"]
            self.assertEqual(final_meta["id"], session_id, (name, final_meta))
            self.assertEqual(final_meta["number"], 1, (name, final_meta))
            self.assertEqual(final_meta["mode"], "ask", (name, final_meta))
            self.assertEqual(final_meta["provider"], "chatgpt", (name, final_meta))
            self.assertEqual(final_meta["model"], model, (name, final_meta))
            self.assertEqual(final_meta["created_at"], created_at, (name, final_meta))
            self.assertEqual(final_meta["user_turns"], 2, (name, final_meta))
            self.assertEqual(final_meta["status"], "complete", (name, final_meta))
            self.assert_messages(final, [
                ("user", 0, 1, QUESTION, []),
                ("assistant", 1, 1, REPLY, []),
                ("user", 2, 2, NEXT_PROMPT, []),
                ("assistant", 3, 2, NEXT_REPLY, []),
            ], (name, "final"))
            final_json = json.dumps(final, ensure_ascii=False)
            for forbidden in (FAILED_PROMPT, PARTIAL, CANARY):
                self.assertNotIn(
                    forbidden,
                    final_json,
                    (name, "failed turn in final history", forbidden),
                )

            final_sessions, final_turns = snapshot(db)
            self.assertEqual(len(final_sessions), 1, (name, final_sessions))
            self.assertEqual(
                final_sessions[0][:6],
                seeded_sessions[0][:6],
                (name, "successful append changed session identity or metadata"),
            )
            self.assertEqual(
                len(final_turns),
                2,
                (name, "expected exactly one successful append", final_turns),
            )
            self.assertEqual(
                [(row[0], row[1], row[3], row[4]) for row in final_turns],
                [(1, 1, QUESTION, REPLY), (1, 2, NEXT_PROMPT, NEXT_REPLY)],
                (name, final_turns),
            )
            self.assertEqual(
                len(fixture.requests),
                3,
                (name, "unexpected extra provider requests", fixture.requests),
            )
            self.assertEqual(
                fixture.gets,
                3,
                (name, "unexpected extra discovery requests"),
            )

    def test_http_error_resume_is_not_saved(self):
        self.run_case("http-500")

    def test_failed_event_resume_is_not_saved(self):
        self.run_case("failed-event")

    def test_truncated_stream_resume_is_not_saved(self):
        self.run_case("truncated-stream")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Leave argv[1] in place for chatgpt_driver until unittest has finished.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
