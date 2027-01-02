#!/usr/bin/env python3
"""Saved session Markdown export fidelity: python3 -B tests/session/test_resume_export.py ./term-llm.

Seeds a three-turn conversation by running the actual CLI with ask/resume
against the synthetic loopback fixture, then exports through fresh processes
using the numbered default in the temporary working directory. Verifies
chronological labels, authored Markdown fidelity, existing redaction and
hidden-data canaries, the message count, unchanged stored transcript, no new
model request, and subcommand help without storage.
"""

import json
import os
import re
import stat
import sys
import unittest

from chatgpt_driver import GPT


SESSION_ROW = re.compile(
    r"#([1-9][0-9]*)\b[^\n]*?\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"
)
HEADING = re.compile(r"(?m)^## (User|Assistant)[ \t]*$")
SIDECARS = ("-journal", "-wal", "-shm")

SYSTEM_CANARY = "synthetic-export-system-canary-2f9a"
REASONING_CANARY = "synthetic-export-reasoning-canary-4b3c"
OPAQUE_CANARY = "synthetic-export-opaque-canary-8d1e"
REDACTION_CANARIES = (
    "user-redaction-canary-6f2a",
    "token-canary-91bd",
    "reply-redaction-canary-73c0",
)
PRIVATE_CANARIES = (
    SYSTEM_CANARY,
    REASONING_CANARY,
    OPAQUE_CANARY,
    *REDACTION_CANARIES,
)

VISIBLE_TURNS = (
    (
        "First *markdown* question\n\n```\nline one\nline two\n```\nUnicode café 雪",
        "First **answer**\n\n- item one\n- item two\nwith café 雪",
    ),
    (
        'Synthetic settings: {"api_key": "user-redaction-canary-6f2a"}\n'
        "Authorization: Bearer token-canary-91bd",
        "Synthetic link: https://example.invalid/reply-redaction-canary-73c0",
    ),
    (
        "Third quoted question: “café”",
        "Third answer: **still bold** and `inline code`",
    ),
)
SECOND_TURN = ("Solo second session prompt", "Solo second reply")


def hidden_reasoning_events(reply):
    """The fixture's visible text plus provider-only reasoning that is never saved."""
    return [
        {"type": "response.output_item.added", "output_index": 1,
         "item": {"type": "reasoning", "id": "rs_fixture", "summary": []}},
        {"type": "response.reasoning_summary_text.delta", "output_index": 1,
         "summary_index": 0, "delta": REASONING_CANARY},
        {"type": "response.output_text.delta", "output_index": 0, "delta": reply},
        {"type": "response.output_item.done", "output_index": 1,
         "item": {"type": "reasoning", "id": "rs_fixture",
                  "encrypted_content": OPAQUE_CANARY,
                  "summary": [{"type": "summary_text", "text": REASONING_CANARY}]}},
        {"type": "response.completed", "response": {
            "id": "resp_fixture", "status": "completed",
            "usage": {"input_tokens": 2, "output_tokens": 3},
        }},
    ]


class SavedMarkdownExport(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        cm = GPT()
        self.fixture = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.root = self.fixture.root
        self.root.chmod(0o700)
        self.fixture.env.update({
            "XDG_DATA_HOME": str(self.root / "xdg-data"),
            "XDG_CACHE_HOME": str(self.root / "xdg-cache"),
            "XDG_STATE_HOME": str(self.root / "xdg-state"),
            "TMPDIR": str(self.root),
        })
        self.db = self.root / "export-history.db"

    def provider_traffic(self):
        return (
            self.fixture.gets,
            len(self.fixture.headers),
            len(self.fixture.requests),
        )

    def run_sessions_raw(self, *args):
        before = self.provider_traffic()
        result = self.fixture.run("--session-db", self.db, "sessions", *args)
        self.assertEqual(
            self.provider_traffic(),
            before,
            f"sessions {args!r} contacted the provider",
        )
        return result

    def run_sessions_ok(self, *args):
        result = self.run_sessions_raw(*args)
        self.assertEqual(
            result.returncode, 0, (args, result.returncode, result.stderr)
        )
        self.assertEqual(result.stderr, b"", args)
        return result.stdout

    def db_state(self):
        info = os.lstat(self.db)
        sidecars = tuple(
            os.path.lexists(self.db.with_name(self.db.name + suffix))
            for suffix in SIDECARS
        )
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            self.db.read_bytes(),
            sidecars,
        )

    @staticmethod
    def expected_markdown(pairs):
        return "# Session Export\n\n" + "".join(
            f"## User\n\n{user}\n\n## Assistant\n\n{assistant}\n\n"
            for user, assistant in pairs
        )

    def seed(self):
        self.fixture.turns = [
            hidden_reasoning_events(VISIBLE_TURNS[0][1]),
            VISIBLE_TURNS[1][1],
            VISIBLE_TURNS[2][1],
            SECOND_TURN[1],
        ]
        commands = (
            (("ask", "--session-db", self.db, "-m", SYSTEM_CANARY,
              VISIBLE_TURNS[0][0]), VISIBLE_TURNS[0][1]),
            (("ask", "--session-db", self.db, "--resume=#1",
              VISIBLE_TURNS[1][0]), VISIBLE_TURNS[1][1]),
            (("ask", "--session-db", self.db, "--resume=#1",
              VISIBLE_TURNS[2][0]), VISIBLE_TURNS[2][1]),
            (("ask", "--session-db", self.db, SECOND_TURN[0]), SECOND_TURN[1]),
        )
        for index, (args, reply) in enumerate(commands, 1):
            result = self.fixture.run(*args)
            self.assertEqual(result.returncode, 0, (index, result.stderr))
            self.assertEqual(result.stderr, b"", index)
            self.assertEqual(
                result.stdout, (reply + "\n\n").encode("utf-8"),
                f"seed turn {index} visible output changed",
            )
            self.assertEqual(
                len(self.fixture.requests), index,
                f"seed turn {index} was retried or skipped",
            )

        self.assertTrue(self.db.is_file(), "completed asks did not create the DB")
        self.assertIn(
            SYSTEM_CANARY, json.dumps(self.fixture.requests[0]),
            "system canary never reached the provider",
        )

        listing = self.run_sessions_ok("list").decode("utf-8")
        rows = SESSION_ROW.findall(listing)
        self.assertEqual(len(rows), 2, listing)
        self.assertEqual({int(number) for number, _ in rows}, {1, 2}, listing)

        details = {
            number: json.loads(
                self.run_sessions_ok("show", "--json", f"#{number}")
            )
            for number in (1, 2)
        }
        first, second = details[1], details[2]
        self.assertEqual(first["session"]["number"], 1)
        self.assertEqual(second["session"]["number"], 2)
        self.assertEqual(first["session"]["user_turns"], 3)
        self.assertEqual(second["session"]["user_turns"], 1)
        self.assertEqual(
            [(message["role"], message["text_content"])
             for message in first["messages"]],
            [
                ("user", VISIBLE_TURNS[0][0]),
                ("assistant", VISIBLE_TURNS[0][1]),
                ("user", "[redacted]"),
                ("assistant", "[redacted]"),
                ("user", VISIBLE_TURNS[2][0]),
                ("assistant", VISIBLE_TURNS[2][1]),
            ],
        )
        self.assertEqual(
            [(message["role"], message["text_content"])
             for message in second["messages"]],
            [("user", SECOND_TURN[0]), ("assistant", SECOND_TURN[1])],
        )

        raw_db = self.db.read_bytes()
        for visible in (
            VISIBLE_TURNS[0][0],
            VISIBLE_TURNS[0][1],
            VISIBLE_TURNS[2][0],
            VISIBLE_TURNS[2][1],
        ):
            self.assertIn(visible.encode("utf-8"), raw_db)
        for canary in PRIVATE_CANARIES:
            self.assertNotIn(
                canary.encode("utf-8"), raw_db,
                f"seed storage unexpectedly retained {canary!r}",
            )
        return first, second

    def test_numbered_default_markdown_export_is_faithful_and_read_only(self):
        first_detail, second_detail = self.seed()
        first_number = first_detail["session"]["number"]
        second_number = second_detail["session"]["number"]
        first_name = f"session-{first_number}.md"
        second_name = f"session-{second_number}.md"
        first_path = self.root / first_name
        second_path = self.root / second_name
        self.assertEqual((first_name, second_name), ("session-1.md", "session-2.md"))
        self.assertFalse(os.path.lexists(first_path))
        self.assertFalse(os.path.lexists(second_path))

        traffic_before = self.provider_traffic()
        store_before = self.db_state()
        self.assertEqual(store_before[-1], (False, False, False))

        # Markdown export using the numbered default in the temporary cwd.
        result = self.run_sessions_raw("export", f"#{first_number}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(
            result.stdout.decode("utf-8"),
            f"Exported 6 messages to {first_name}\n",
        )
        info = os.lstat(first_path)
        self.assertTrue(stat.S_ISREG(info.st_mode), "default export is not regular")
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        exported = first_path.read_text(encoding="utf-8")
        expected_first = self.expected_markdown([
            (VISIBLE_TURNS[0][0], VISIBLE_TURNS[0][1]),
            ("[redacted]", "[redacted]"),
            (VISIBLE_TURNS[2][0], VISIBLE_TURNS[2][1]),
        ])
        self.assertEqual(exported, expected_first)
        self.assertEqual(
            HEADING.findall(exported),
            ["User", "Assistant"] * 3,
            "saved turns were not exported in chronological dialogue order",
        )
        self.assertEqual(exported.count("[redacted]"), 2)
        for visible in (
            VISIBLE_TURNS[0][0], VISIBLE_TURNS[0][1],
            VISIBLE_TURNS[2][0], VISIBLE_TURNS[2][1],
        ):
            self.assertIn(visible, exported)
        for canary in PRIVATE_CANARIES:
            self.assertNotIn(canary, exported)
            self.assertNotIn(canary.encode("utf-8"), result.stdout + result.stderr)
        self.assertNotIn(SECOND_TURN[0], exported)

        # A second real session proves the default number comes from metadata.
        result = self.run_sessions_raw("export", f"#{second_number}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(
            result.stdout.decode("utf-8"),
            f"Exported 2 messages to {second_name}\n",
        )
        second_exported = second_path.read_text(encoding="utf-8")
        self.assertEqual(
            second_exported,
            self.expected_markdown([SECOND_TURN]),
        )
        self.assertEqual(HEADING.findall(second_exported), ["User", "Assistant"])
        self.assertNotIn(VISIBLE_TURNS[0][0], second_exported)

        # The Go compatibility flags are recognized, never invent stored fields,
        # and --include-audio warns for Markdown just like Go.
        flagged_name = "flagged-export.md"
        flagged_path = self.root / flagged_name
        result = self.run_sessions_raw(
            "export", "--include-system", "--include-reasoning",
            "--include-raw-reasoning", "--include-audio",
            f"#{first_number}", flagged_name,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.decode("utf-8"),
            f"Exported 6 messages to {flagged_name}\n",
        )
        self.assertIn(
            b"WARNING: --include-audio is ignored for non-HTML output; "
            b"use an .html or .htm filename to embed recordings.",
            result.stderr,
        )
        self.assertEqual(flagged_path.read_bytes(), first_path.read_bytes())
        flagged = flagged_path.read_text(encoding="utf-8")
        for canary in PRIVATE_CANARIES:
            self.assertNotIn(canary, flagged)

        quiet_name = "boolean-flags.md"
        quiet_path = self.root / quiet_name
        result = self.run_sessions_raw(
            "export", "--include-system=true", "--include-reasoning=false",
            "--include-raw-reasoning=false", "--include-audio=false",
            f"#{first_number}", quiet_name,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(
            result.stdout.decode("utf-8"),
            f"Exported 6 messages to {quiet_name}\n",
        )
        self.assertEqual(quiet_path.read_bytes(), first_path.read_bytes())

        # Neither export nor projection contacted a model or changed the store.
        self.assertEqual(self.provider_traffic(), traffic_before)
        self.assertEqual(self.db_state(), store_before, "export mutated the session store")
        for suffix in SIDECARS:
            self.assertFalse(
                os.path.lexists(self.db.with_name(self.db.name + suffix)), suffix
            )
        self.assertEqual(
            json.loads(self.run_sessions_ok("show", "--json", f"#{first_number}")),
            first_detail,
        )
        self.assertEqual(
            json.loads(self.run_sessions_ok("show", "--json", f"#{second_number}")),
            second_detail,
        )
        self.assertEqual(self.provider_traffic(), traffic_before)
        self.assertEqual(self.db_state(), store_before)

    def test_help_and_disabled_export_do_not_open_storage(self):
        help_db = self.root / "help-must-not-exist.db"
        result = self.fixture.run(
            "--session-db", help_db, "sessions", "export", "--help"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        help_text = result.stdout.decode("utf-8")
        self.assertIn("Usage:\n  term-llm sessions export", help_text)
        self.assertIn("Export session as Markdown or HTML", help_text)
        self.assertNotIn("\x1b", help_text)
        for option in (
            "--include-system", "--include-reasoning",
            "--include-raw-reasoning", "--include-audio",
            "--session-db", "--no-session",
        ):
            self.assertIn(option, help_text)
        self.assertFalse(os.path.lexists(help_db))
        self.assertEqual(self.provider_traffic(), (0, 0, 0))

        short = self.fixture.run(
            "--session-db", help_db, "sessions", "export", "-h"
        )
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertEqual(short.stderr, b"")
        self.assertEqual(short.stdout, result.stdout)
        self.assertFalse(os.path.lexists(help_db))

        bare = self.fixture.run("sessions", "export", "--help")
        self.assertEqual(bare.returncode, 0, bare.stderr)
        self.assertEqual(bare.stderr, b"")
        self.assertEqual(bare.stdout, result.stdout)
        self.assertFalse(os.path.lexists(self.root / "session-1.md"))
        self.assertEqual(self.provider_traffic(), (0, 0, 0))

        missing_db = self.root / "missing-export.db"
        cases = (
            (("--no-session", "sessions", "export", "#1"), "disabled storage", b"disabled"),
            (("sessions", "export", "#1"), "missing default database", b"session not found"),
            (
                ("--session-db", missing_db, "sessions", "export", "#1"),
                "missing database",
                b"session not found",
            ),
        )
        for args, label, expected in cases:
            with self.subTest(label=label):
                proc = self.fixture.run(*args)
                self.assertNotEqual(proc.returncode, 0, (label, proc.stdout))
                self.assertGreater(proc.returncode, 0, label)
                self.assertEqual(proc.stdout, b"", f"{label} wrote success stdout")
                self.assertIn(expected, proc.stderr.lower(), label)
                self.assertLessEqual(len(proc.stderr), 4096, label)
                self.assertFalse(
                    os.path.lexists(self.root / "session-1.md"),
                    f"{label} created output",
                )
                self.assertEqual(self.provider_traffic(), (0, 0, 0))
        self.assertFalse(os.path.lexists(missing_db))
        for suffix in SIDECARS:
            self.assertFalse(
                os.path.lexists(help_db.with_name(help_db.name + suffix)), suffix
            )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
