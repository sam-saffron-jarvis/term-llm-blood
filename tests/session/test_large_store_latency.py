#!/usr/bin/env python3
"""Large Go v87 session store latency regression test:
python3 -B tests/session/test_large_store_latency.py ./term-llm.
"""

import json
import sqlite3
import sys
import time
import unittest
from contextlib import closing

from chatgpt_driver import GPT


REPLY_ONE = "First synthetic reply."
REPLY_TWO = "Second synthetic reply."
REPLY_THREE = "Resumed synthetic reply."


class LargeSessionStoreLatency(unittest.TestCase):
    def test_ask_resume_list_and_show_do_not_scan_all_sessions(self):
        with GPT() as fixture:
            fixture.turns = [REPLY_ONE, REPLY_TWO, REPLY_THREE]
            db = fixture.root / "large_history.db"

            # Create canonical Go v87 store via one initial ask.
            seeded = fixture.run("ask", "--session-db", db, "seed question")
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            self.assertEqual(seeded.stderr, b"")

            # Seed 300 historical sessions x 60 messages (18,000 messages).
            # Before scoped projection, saving a single new ask projected every
            # session and message in the store (O(N * M^2)), taking many seconds
            # here and hanging on multi-gigabyte stores.
            parts_u = json.dumps([{"Type": "text", "Text": "historical user prompt " * 8}])
            parts_a = json.dumps([{"Type": "text", "Text": "historical assistant reply " * 8}])
            with closing(sqlite3.connect(str(db))) as conn:
                with conn:
                    for num in range(2, 302):
                        sid = f"20260601-120000-{num:016x}"
                        conn.execute(
                            "INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, "
                            "mode, origin, status, user_turns, llm_turns, tool_calls, created_at, updated_at, "
                            "last_user_message_at, last_message_at) "
                            "VALUES(?, ?, '', 'sum', 'chatgpt', 'chatgpt', 'gpt-5', 'chat', 'tui', "
                            "'complete', 30, 30, 0, '2026-06-01 12:00:00', '2026-06-01 12:00:05', "
                            "'2026-06-01 12:00:00', '2026-06-01 12:00:05')",
                            (sid, num),
                        )
                        rows = [
                            (
                                sid,
                                "user" if seq % 2 == 0 else "assistant",
                                parts_u if seq % 2 == 0 else parts_a,
                                "historical prompt" if seq % 2 == 0 else "historical reply",
                                seq,
                                seq,
                                "2026-06-01 12:00:01",
                            )
                            for seq in range(60)
                        ]
                        conn.executemany(
                            "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, "
                            "sequence, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                            rows,
                        )

            # 1. Fresh ask save must be O(1) w.r.t. existing session count.
            t0 = time.monotonic()
            saved = fixture.run("ask", "--session-db", db, "hi")
            ask_elapsed = time.monotonic() - t0
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stderr, b"")
            self.assertIn(REPLY_TWO.encode(), saved.stdout)
            self.assertLess(ask_elapsed, 2.0, f"ask save took {ask_elapsed:.2f}s on 300-session store")

            # 2. Resume + append to session #302 must only project session #302.
            t0 = time.monotonic()
            resumed = fixture.run("ask", "--session-db", db, "--resume=302", "follow up")
            resume_elapsed = time.monotonic() - t0
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(resumed.stderr, b"")
            self.assertIn(REPLY_THREE.encode(), resumed.stdout)
            self.assertLess(resume_elapsed, 2.0, f"ask --resume took {resume_elapsed:.2f}s")

            # 3. sessions show #302 and sessions list must stay bounded and fast.
            t0 = time.monotonic()
            shown = fixture.run("--session-db", db, "sessions", "show", "--json", "#302")
            show_elapsed = time.monotonic() - t0
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertLess(show_elapsed, 2.0, f"sessions show took {show_elapsed:.2f}s")
            payload = json.loads(shown.stdout)
            self.assertEqual(
                [(m["role"], m["text_content"]) for m in payload["messages"]],
                [("user", "hi"), ("assistant", REPLY_TWO), ("user", "follow up"), ("assistant", REPLY_THREE)],
            )

            t0 = time.monotonic()
            listed = fixture.run("--session-db", db, "sessions", "list")
            list_elapsed = time.monotonic() - t0
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertLess(list_elapsed, 2.0, f"sessions list took {list_elapsed:.2f}s")
            self.assertIn(b"#302", listed.stdout)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
