#!/usr/bin/env python3
"""Chat help and palette scope checks: run with ./term-llm.

Usage: python3 -B tests/chat/test_session_help_scope.py ./term-llm [-v]

Checks the real `chat --help` output, interactive help and the Ctrl+P palette
through a PTY, and that read-only inspection still works with storage disabled.
The assertions describe the syntax this port actually implements rather than
requiring snapshot equality with Go's richer help text.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from chat_driver import Chat


BINARY: Path | None = None
TIMEOUT = 8

LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--([a-z][a-z0-9-]*)")
SHORT_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])-([A-Za-z])(?=[,\s=\[]|$)")
SLASH_COMMAND_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])/([a-z][a-z0-9-]*)(?![A-Za-z0-9_./-])"
)
class HelpScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="help-scope-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()

    def env(self):
        # Whitelist the environment and keep provider traffic inert.
        return {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TERM": "xterm-256color",
            "LC_ALL": "C.UTF-8",
            "SHELL": "/bin/sh",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "BLOOD_BASE_URL": "http://127.0.0.1:1/v1",
        }

    def run_cli(self, *args):
        try:
            return subprocess.run(
                [str(BINARY), *args],
                cwd=self.root,
                env=self.env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {TIMEOUT}s")

    def test_chat_help_matches_cli_and_command_scope(self):
        outputs = []
        for args in (
            ("chat", "--help"),
            ("chat", "-h"),
            ("help", "chat"),
        ):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, b"", proc.stderr)
                self.assertTrue(proc.stdout.endswith(b"\n"), proc.stdout)
                outputs.append(proc.stdout)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], outputs[2])

        text = outputs[0].decode("utf-8")
        self.assertIn("term-llm chat [@agent] [flags]", text)
        _, slash_text = text.split("\nSlash commands:\n", 1)
        flags_text = text.split("\nFlags:\n", 1)[1]
        self.assertEqual(set(LONG_FLAG_RE.findall(flags_text)), {
            "agent", "approval", "auto", "help", "max-turns", "mcp", "mcp-config",
            "native-search", "no-native-search", "no-search", "no-session", "no-web-fetch",
            "provider", "resume", "search", "session-db", "skills", "stats", "strict-mcp-config",
            "system-message", "tools", "yolo",
        })
        self.assertEqual(set(SHORT_FLAG_RE.findall(flags_text)), {"a", "h", "m", "p", "r", "s"})
        for command in ("/save", "/resume", "/tree", "/inspect", "/export", "/copy", "/skills", "/mcp"):
            self.assertIn(command, slash_text)
        # Go's CLI text is static; additional palette capabilities are tested interactively.
        for forbidden in ("--save", "--name", "--session-name", "--title", "--auto-title", "sessions.name"):
            self.assertNotIn(forbidden, text.lower())

    def test_interactive_help_palette_and_read_only_inspection(self):
        # Both documented storage vetoes are active. The loopback fixture owns
        # the process and never reaches a real model.
        with Chat(
            args=("--no-session=true",),
            turns=[["acknowledged"]],
            cols=100,
            rows=32,
            config_suffix="sessions: {enabled: false}\n",
        ) as chat:
            chat.send("inspect this turn\r")
            chat.expect("acknowledged")
            self.assertEqual(len(chat.requests), 1, chat.requests)
            self.assertEqual(
                chat.requests[0]["messages"][-1],
                {"role": "user", "content": "inspect this turn"},
            )

            # Go uses a bounded completion popup (composer/commands.go).
            # Query later rows instead of assuming every command is visible.
            chat.send(b"\x10")
            chat.expect("Commands")
            chat.expect("Stop work in this conversation")
            chat.send("save")
            chat.expect("Commands › /save")
            chat.read(0.1)
            from chat_session_fixture import Screen
            screen = Screen(32, 100)
            screen.feed(chat.raw.decode('utf-8', errors='replace'))
            filtered = screen.text()
            self.assertIn("Commands › /save", filtered)
            self.assertIn("/save", filtered)
            self.assertIn("Save session with a name", filtered)
            self.assertNotIn("/resume", filtered)
            self.assertEqual(set(SLASH_COMMAND_RE.findall(filtered)), {"save"})

            # Esc closes completion, then the second Esc clears its slash draft.
            chat.send(b"\x1b")
            chat.read(0.15)
            chat.send(b"\x1b")
            chat.read(0.15)

            # Go showHelpModal lists all available commands before the keys.
            mark = len(chat.text)
            chat.send(b"\x08")
            chat.expect("Slash commands")
            for _ in range(3):
                chat.send("\x1b[6~")
                chat.read(0.12)
            flat_help = " ".join(chat.text[mark:].split())
            for token in ("/save", "/resume", "/tree", "/inspect", "/transcript", "/export",
                          "/copy", "/code", "/skills", "/mcp", "/swarm", "Ctrl+J", "Shift+Enter",
                          "Tab", "recall", "Esc"):
                with self.subTest(help_token=token):
                    self.assertIn(token, flat_help)
            self.assertRegex(flat_help, r"(?i)/save\s+\[NAME\]")
            self.assertRegex(flat_help, r"(?i)Ctrl\+J[^.]*newline")
            self.assertRegex(flat_help, r"(?i)Tab[^.]*(?:complete|completion|hint)")
            self.assertRegex(flat_help, r"(?i)(?:Up\s*/\s*Down|arrows?)[^.]*recall")
            self.assertRegex(flat_help, r"(?i)Esc[^.]*cancel")
            registered = set(SLASH_COMMAND_RE.findall(flat_help))
            self.assertTrue({"save", "resume", "tree"} <= registered, flat_help)

            # Esc closes help.
            chat.send(b"\x1b")
            chat.read(0.2)

            # The advertised /save command is recognized, but disabled storage
            # produces the documented veto instead of sending or opening a DB.
            chat.send("/save Scope check\r")
            chat.expect("Session storage is disabled.")
            self.assertIn("Session storage is disabled.", chat.text)
            self.assertEqual(len(chat.requests), 1, chat.requests)
            self.assertEqual(
                chat.requests[0]["messages"][-1]["content"], "inspect this turn"
            )
            db_files = sorted(
                str(path.relative_to(Path(chat.root)))
                for path in Path(chat.root).rglob("*")
                if path.is_file()
                and path.name.endswith(
                    (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm")
                )
            )
            self.assertEqual(db_files, [], f"unexpected session store: {db_files}")

            # Read-only inspection remains available with storage disabled,
            # after the name command was vetoed, and still shows the turn.
            mark = len(chat.text)
            chat.send(b"\x0f")
            chat.expect("Inspector")
            chat.expect("Messages: 2")
            chat.expect("User: inspect this turn")
            chat.expect("Assistant: acknowledged")
            inspect_view = chat.text[mark:]
            for token in (
                "Inspector",
                "Messages: 2",
                "User: inspect this turn",
                "Assistant: acknowledged",
            ):
                with self.subTest(inspect_token=token):
                    self.assertIn(token, inspect_view)
            self.assertEqual(len(chat.requests), 1, chat.requests)

            chat.send(b"\x1b")
            chat.read(0.2)
            self.assertEqual(chat.quit(), 0)
            self.assertEqual(len(chat.requests), 1, chat.requests)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(
            f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]"
        )
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    sys.argv[1] = str(BINARY)
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
