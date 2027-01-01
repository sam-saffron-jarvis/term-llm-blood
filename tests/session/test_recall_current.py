#!/usr/bin/env python3
"""Current recall against a private canonical store and a loopback provider."""
from contextlib import closing
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
import unittest

from chatgpt_driver import GPT, sse_chunks
from chat_session_fixture import OfflineChat
from session_inspect_fixture import IDS, create_v87

STAMP = "2026-01-02T03:04:05Z"
DB_NAME = "recall.sqlite3"


def seed(path, boundary, mode="ask", provider="chatgpt", model="gpt-6.2-sol-medium"):
    create_v87(path)
    with closing(sqlite3.connect(path)) as db, db:
        for n in (1, 2):
            db.execute(
                """INSERT INTO sessions (id,number,agent,provider,model,mode,origin,status,
                       created_at,updated_at,last_user_message_at,last_message_at,user_turns,compaction_seq,compaction_count)
                   VALUES (?,?, 'developer',?,?,?,'tui','complete',?,?,?,?,1,?,?)""",
                (IDS[n], n, provider, model, mode, STAMP, STAMP, STAMP, STAMP, boundary, int(boundary >= 0)),
            )

        def message(n, seq, role, text, parts=None, tail=False):
            if parts is None:
                parts = [{"Type": "text", "Text": text}]
            db.execute(
                """INSERT INTO messages (session_id,sequence,turn_index,role,text_content,
                       parts,created_at,compaction_tail) VALUES (?,?,1,?,?,?,?,?)""",
                (IDS[n], seq, role, text, json.dumps(parts), STAMP, tail),
            )

        # Blood's legacy resume projection intentionally accepts dense text
        # pairs only. Typed parts and tool receipts are covered in Blood tests.
        message(1, 0, "user", "Find the amber compass")
        message(1, 1, "assistant", "The amber compass is intact")
        message(1, 2, "user", "[Context Compaction] HiddenSyntheticText")
        message(1, 3, "assistant", "I've reviewed the context summary. I'll continue from where we left off.")
        message(1, 4, "user", "api_key: sk-synthetic_credential_value")
        message(1, 5, "assistant", "Confirmed")
        message(2, 0, "user", "amber compass is in another private chat")
        message(2, 1, "assistant", "OtherPrivateSession")


def call(name, args, n):
    item = {"type": "function_call", "id": f"item_{n}", "call_id": f"call_{n}",
            "name": name, "arguments": json.dumps(args)}
    return [{"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": {"output": [item], "status": "completed"}}]


def result(fixture, n):
    request = fixture.requests[n]
    items = request.get("input", [])
    outputs = [row["output"] for row in items if row.get("type") == "function_call_output"]
    return outputs[-1]


class RecallTest(unittest.TestCase):
    def test_bound_tools_pages_and_privacy(self):
        with GPT() as f:
            seed(f.root / DB_NAME, 2)

            def open_hit(handler, _):
                ref = json.loads(result(f, 1))["hits"][0]["ref"]
                handler.reply(200, sse_chunks(call("session_read", {"at": ref}, 2)), "text/event-stream")

            def continue_search(handler, _):
                cursor = json.loads(result(f, 1))["next"]
                handler.reply(200, sse_chunks(call("session_search", {"cursor": cursor}, 3)), "text/event-stream")

            f.turns = [call("session_search", {"query": "AMBER compass", "limit": 1}, 1), open_hit,
                       continue_search, call("session_read", {"view": "tools"}, 4),
                       call("session_read", {"session_id": IDS[2]}, 5), "done"]
            p = f.run("ask", "--session-db", DB_NAME, f"--resume={IDS[1]}",
                      "--tools=session_search,session_read", "Retrieve the earlier requirements")
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
            self.assertEqual(len(f.requests), 6)
            specs = {t["name"]: t for t in f.requests[0]["tools"]}
            self.assertEqual(set(specs), {"session_search", "session_read"})
            self.assertNotIn("session_id", specs["session_read"]["parameters"]["properties"])
            first = json.loads(result(f, 1))
            self.assertEqual(first["scope"], "current")
            self.assertEqual(first["limited_by"], "count")
            self.assertTrue(first["hits"][0]["before_compaction"])
            second = json.loads(result(f, 3))
            self.assertNotEqual(first["hits"][0]["ref"], second["hits"][0]["ref"])
            page = json.loads(result(f, 2))
            self.assertIn("Find the amber compass", [i.get("text") for i in page["items"]])
            self.assertIn("The amber compass is intact", [i.get("text") for i in page["items"]])
            self.assertTrue(any(i.get("redacted") for i in page["items"]))
            receipts = json.loads(result(f, 4))["items"]
            self.assertEqual(receipts, [])
            self.assertEqual(json.loads(result(f, 5))["error"], "unavailable")
            results = "\n".join(result(f, n) for n in range(1, 6))
            for hidden in ("HiddenSyntheticText", "synthetic_credential_value", "OtherPrivateSession"):
                self.assertNotIn(hidden, results)
            self.assertLessEqual(len(result(f, 1).encode()), 4096)
            self.assertLessEqual(len(result(f, 2).encode()), 12288)

    def test_stale_compaction_cannot_offer_or_execute_recall(self):
        with GPT() as f:
            seed(f.root / DB_NAME, 3000)  # Boundary exceeds every persisted row.
            f.turns = [call("session_read", {}, 1), "done"]
            p = f.run("ask", "--session-db", DB_NAME, f"--resume={IDS[1]}",
                      "--tools=session_read,read_file", "Uncompacted request")
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
            self.assertNotIn("session_read", [t["name"] for t in f.requests[0]["tools"]])
            self.assertIn('tool "session_read" is unavailable', result(f, 1))
            self.assertNotIn("amber compass", result(f, 1))


    def test_visible_tool_is_rechecked_at_dispatch(self):
        with GPT() as f:
            db_path = f.root / DB_NAME
            seed(db_path, 2)

            def revoke_after_offer(handler, _):
                with closing(sqlite3.connect(db_path)) as db, db:
                    db.execute("UPDATE sessions SET origin='telegram' WHERE id=?", (IDS[1],))
                handler.reply(200, sse_chunks(call("session_read", {"view": "prompts"}, 1)), "text/event-stream")

            f.turns = [revoke_after_offer, "done"]
            p = f.run("ask", "--session-db", DB_NAME, f"--resume={IDS[1]}",
                      "--tools=session_read,read_file", "Fetch the old prompts")
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
            self.assertIn("session_read", [t["name"] for t in f.requests[0]["tools"]])
            self.assertNotIn("session_read", [t["name"] for t in f.requests[1]["tools"]])
            self.assertIn('tool "session_read" is unavailable', result(f, 1))
            self.assertNotIn("amber compass", result(f, 1))

    def test_chat_dispatches_the_same_current_only_prompt_view(self):
        with tempfile.TemporaryDirectory(prefix="recall-chat-") as root:
            with OfflineChat(Path(sys.argv[1]).resolve(), Path(root)) as f:
                seed(f.db, 2, "chat", "ollama", "fixture:latest")
                f.tool("session_read", {"view": "prompts", "at": "last_compaction"})
                f.reply("Recall complete")
                with f.launch(f"--resume={IDS[1]}", "--tools=session_read", "--no-search", "Show the earlier prompt") as tty:
                    # Drain the initial history paint before waiting on the loopback
                    # server: a full PTY buffer can block chat before its first POST.
                    tty.expect("Recall complete")
                    first = f.wait_request(0)
                    self.assertEqual([t["function"]["name"] for t in first["tools"]], ["session_read"])
                    second = f.wait_request(1)
                    body = next(m["content"] for m in second["messages"] if m["role"] == "tool")
                    self.assertEqual([i["preview"] for i in json.loads(body)["items"]], ["Find the amber compass"])
                    tty.send(b"/quit\r")


if __name__ == "__main__":
    sys.argv[1:] = sys.argv[1:2]  # Preserve binary for the fixture, not unittest's option parser.
    unittest.main(argv=[sys.argv[0]])
