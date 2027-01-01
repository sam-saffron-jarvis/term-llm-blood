#!/usr/bin/env python3
"""Ask read_file persistence privacy: python3 -B tests/session/test_history_ask_tools.py ./term-llm.

Runs a real native ask against the loopback fixture with read_file enabled,
an offline tool-result continuation, a system preamble, an inline -f
attachment, and piped stdin. The stored turn and every sessions projection
must retain only the authored question, the safe attempt label, and the final
visible answer.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

from ask_driver import Ask, tool


DB_NAME = "ask-tools.sqlite3"
QUESTION = "Summarize the synthetic ledger."
FINAL = "Final answer: the synthetic ledger is balanced."

TOOL_ARG_CANARY = "TOOLARG-CANARY-9b41d7"
TOOL_PATH = f"{TOOL_ARG_CANARY}.txt"
RESULT_CANARY = "RESULT-CANARY-4e82a1"
CALL_ID = "callcanary-7a9e21"
PREAMBLE_CANARY = "PREAMBLE-CANARY-2c9d14"
SYSTEM_PREAMBLE_CANARY = "SYSTEM-PREAMBLE-CANARY-6a7e33"
ATTACH_CANARY = "ATTACH-CANARY-1f8c55"
STDIN_CANARY = "PIPE-CANARY-7d3b92"
ATTACHMENT_NAME = "inline-attachment-c0ffee.txt"

FRAMING_MARKERS = (
    "<<<<< FILE:",
    "<<<<< END FILE >>>>>",
    "<<<<< STDIN >>>>>",
    "<<<<< END STDIN >>>>>",
)
PRIVATE_CANARIES = (
    TOOL_ARG_CANARY,
    RESULT_CANARY,
    CALL_ID,
    PREAMBLE_CANARY,
    SYSTEM_PREAMBLE_CANARY,
    ATTACH_CANARY,
    STDIN_CANARY,
    ATTACHMENT_NAME,
)
FORBIDDEN_TEXT = PRIVATE_CANARIES + FRAMING_MARKERS

SESSION_ROW = r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"


def run_sessions(binary: Path, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Launch a fresh native process in the same isolated HOME/XDG/cwd."""
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "XDG_DATA_HOME": str(root / ".data"),
        "XDG_CACHE_HOME": str(root / ".cache"),
        "XDG_STATE_HOME": str(root / ".state"),
        "LC_ALL": "C.UTF-8",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    return subprocess.run(
        [str(binary), "--session-db", DB_NAME, "sessions", *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def tool_messages(request: dict) -> list[dict]:
    return [m for m in request.get("messages", []) if m.get("role") == "tool"]


class AskToolPersistenceTest(unittest.TestCase):
    def test_ask_tool_continuation_saves_only_safe_label_and_visible_answer(self) -> None:
        binary = Path(sys.argv[1]).resolve(strict=True)
        turns = [
            [
                PREAMBLE_CANARY,
                tool(
                    id=CALL_ID,
                    name="read_file",
                    arguments=json.dumps({"path": TOOL_PATH}),
                ),
            ],
            [FINAL],
        ]
        files = {
            TOOL_PATH: f"{RESULT_CANARY}\nsecond target line\n",
            ATTACHMENT_NAME: f"{ATTACH_CANARY}\nattached context line\n",
        }
        args = (
            "--porcelain",
            "--session-db",
            DB_NAME,
            "--tools",
            "read_file",
            "--system-message",
            SYSTEM_PREAMBLE_CANARY,
            "-f",
            ATTACHMENT_NAME,
        )

        with Ask(
            args=args,
            turns=turns,
            question=QUESTION,
            stdin=f"{STDIN_CANARY}\npiped context line\n",
            files=files,
            start=0.05,
            gap=0.03,
        ) as run:
            code = run.finish(timeout=10)
            combined = run.stdout + run.stderr
            self.assertEqual(code, 0, (code, run.stdout, run.stderr))
            # Go porcelain suppresses status rows, not prior assistant prose.
            # Neither string should introduce session or approval diagnostics.
            self.assertEqual(run.stdout, f"{PREAMBLE_CANARY}{FINAL}\n\n".encode(), run.stdout)
            self.assertEqual(run.stderr, b"", run.stderr)
            self.assertNotIn(b"Allow ", combined)
            self.assertNotIn(b"approval", combined.lower())
            self.assertEqual(len(run.requests), 2, "expected offline tool continuation")

            first, followup = run.requests
            first_tools = [
                entry.get("function", {}).get("name")
                for entry in first.get("tools", [])
                if isinstance(entry, dict)
            ]
            self.assertIn("read_file", first_tools)
            first_blob = json.dumps(first)
            for expected in (
                QUESTION,
                SYSTEM_PREAMBLE_CANARY,
                ATTACHMENT_NAME,
                ATTACH_CANARY,
                STDIN_CANARY,
                "<<<<< FILE:",
                "<<<<< STDIN >>>>>",
            ):
                self.assertIn(expected, first_blob)

            # Both the tool argument and its real result reached the provider
            # follow-up, together with the tool-call preamble; none may persist.
            followup_blob = json.dumps(followup)
            for expected in (
                PREAMBLE_CANARY,
                CALL_ID,
                TOOL_ARG_CANARY,
                RESULT_CANARY,
                SYSTEM_PREAMBLE_CANARY,
                ATTACH_CANARY,
                STDIN_CANARY,
            ):
                self.assertIn(expected, followup_blob)
            results = tool_messages(followup)
            self.assertTrue(
                any(RESULT_CANARY in str(message.get("content", "")) for message in results),
                results,
            )

            db = run.root / DB_NAME
            self.assertTrue(db.is_file(), "completed opt-in ask did not create the DB")
            raw = db.read_bytes()
            self.assertIn(QUESTION.encode(), raw)
            self.assertIn(FINAL.encode(), raw)
            self.assertIn(b"read_file", raw)
            for value in FORBIDDEN_TEXT:
                self.assertNotIn(value.encode(), raw, f"raw DB leaked {value!r}")

            def read(*args: str) -> str:
                result = run_sessions(binary, run.root, *args)
                self.assertEqual(
                    result.returncode, 0, (args, result.returncode, result.stderr)
                )
                self.assertEqual(result.stderr, "", (args, result.stderr))
                return result.stdout

            listing = read("list")
            self.assertIn("ask", listing)
            self.assertIn("ollama", listing)
            self.assertIn(QUESTION, listing)
            rows = re.findall(SESSION_ROW, listing)
            self.assertEqual(len(rows), 1, listing)
            number, session_id = rows[0]
            for value in FORBIDDEN_TEXT:
                self.assertNotIn(value, listing, f"list leaked {value!r}")
            self.assertNotIn(session_id, run.stdout.decode())

            shown = read("show", session_id)
            user_line = f"user: {QUESTION}"
            tool_line = "tool: read_file"
            assistant_line = f"assistant: {FINAL}"
            self.assertIn(f"Session: {session_id}", shown)
            for line in (user_line, tool_line, assistant_line):
                self.assertIn(line, shown)
            self.assertLess(shown.index(user_line), shown.index(tool_line))
            self.assertLess(shown.index(tool_line), shown.index(assistant_line))
            for value in FORBIDDEN_TEXT:
                self.assertNotIn(value, shown, f"show text leaked {value!r}")

            detail_text = read("show", "--json", f"#{number}")
            detail = json.loads(detail_text)
            metadata = detail["session"]
            self.assertEqual(metadata["id"], session_id)
            self.assertEqual(metadata["number"], int(number))
            self.assertEqual(metadata["mode"], "ask")
            self.assertEqual(metadata["provider"], "ollama")
            self.assertEqual(metadata["status"], "complete")
            self.assertEqual(metadata["user_turns"], 1)
            actual_messages = [
                (
                    message["role"],
                    message["sequence"],
                    message["turn_index"],
                    message["text_content"],
                    message["parts"],
                )
                for message in detail["messages"]
            ]
            self.assertEqual(
                actual_messages,
                [
                    ("user", 0, 1, QUESTION, []),
                    ("tool", 1, 1, "read_file", []),
                    ("assistant", 2, 1, FINAL, []),
                ],
            )
            for value in FORBIDDEN_TEXT:
                self.assertNotIn(value, detail_text, f"show JSON leaked {value!r}")

            matches = read("search", "balanced")
            self.assertEqual(re.findall(SESSION_ROW, matches), [(number, session_id)], matches)
            self.assertIn("balanced", matches)
            for value in FORBIDDEN_TEXT:
                self.assertNotIn(value, matches, f"search leaked {value!r}")

            # A literal search for any private context must find no session
            # and must not echo the query back in the projection.
            for value in PRIVATE_CANARIES:
                result = run_sessions(binary, run.root, "search", value)
                self.assertEqual(
                    result.returncode, 0, (value, result.returncode, result.stderr)
                )
                output = result.stdout + result.stderr
                self.assertNotIn(value, output, f"search echoed {value!r}")
                self.assertNotIn(session_id, output, f"search matched {value!r}")
                self.assertIn("No results found.", result.stdout)

            self.assertEqual(len(run.requests), 2, "sessions projections contacted the provider")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
