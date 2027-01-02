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

# CLI flags accepted by chat_args and the global session/config prefix. A help
# surface may describe these but must not imply new options for naming a chat.
SUPPORTED_CHAT_LONG_FLAGS = frozenset({
    "agent",
    "approval",
    "auto",
    "config",
    "help",
    "max-turns",
    "mcp",
    "mcp-config",
    "no-session",
    "no-spinner",
    "prompt",
    "provider",
    "resume",
    "session-db",
    "skills",
    "strict-mcp-config",
    "system-message",
    "timeout",
    "tools",
    "yolo",
})
SUPPORTED_CHAT_SHORT_FLAGS = frozenset({"a", "h", "m", "p", "q", "r"})

# The pinned Go TUI renders its help from AllCommands (commands_goal.go).
# Blood's CLI help and the interactive UI should use the same catalog, not a
# second command list in this test. Capability-filtered rows may be absent.
COMMAND_ROW_RE = re.compile(r"^  /([a-z][a-z0-9-]*)\b(.*?) — ", re.MULTILINE)


def registry_names(text):
    names = set()
    for name, suffix in COMMAND_ROW_RE.findall(text):
        names.add(name)
        aliases = re.search(r" \(([a-z?]+(?:, [a-z?]+)*)\)$", suffix)
        if aliases:
            names.update(aliases[1].split(", "))
    return names


# The only configuration key chat help needs to mention is the existing
# sessions.enabled veto. In particular there is no YAML storage option for a
# chat name: naming is a `/save` command on an existing saved conversation.
ALLOWED_YAML_KEYS = frozenset({"sessions.enabled", "sessions.path"})
# Dotted code-mode API names are not YAML keys.
CODE_MODE_API_NAMES = frozenset({"swarm.help", "swarm.run"})

UNSUPPORTED_GO_HELP_TOKENS = (
    # Go-only flags.
    "--worktree",
    "--json",
    "--debug",
    "--auto-pick",
    "--shell",
    "--no-search",
)

LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--([a-z][a-z0-9-]*)")
SHORT_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])-([A-Za-z])(?=[,\s=\[]|$)")
SLASH_COMMAND_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])/([a-z][a-z0-9-]*)(?![A-Za-z0-9_./-])"
)
YAML_DOTTED_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])([a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+)"
    r"(?![A-Za-z0-9_./-])"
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
        self.assertTrue(text.strip())
        self.assertIn("term-llm", text)
        self.assertIn("chat [flags] [prompt]", text)

        # The existing CLI flags remain advertised accurately.
        for option in (
            "--provider",
            "--system-message",
            "--agent",
            "--skills",
            "--max-turns",
            "--approval", "Shift+Tab", "Guardian",
            "--tools",
            "--mcp",
            "--mcp-config",
            "--strict-mcp-config",
            "--timeout",
            "--no-spinner",
            "--prompt",
            "--session-db PATH",
            "--no-session[=BOOL]",
            "--resume[=SELECTOR]",
            "--help",
        ):
            with self.subTest(option=option):
                self.assertIn(option, text)

        # The wave-08 command syntax is present and is the only way naming is
        # advertised. A chat name is not a new CLI flag or YAML key.
        for command in (
            "/save",
            "/resume",
            "/tree",
            "/inspect",
            "/transcript",
            "/export",
            "/copy",
            "/code",
            "/skills",
            "/mcp",
            "/swarm",
        ):
            with self.subTest(command=command):
                self.assertIn(command, text)
        self.assertRegex(text, r"(?i)/save\s+\[NAME\]")

        # Compare every option/command mentioned by help with the implemented
        # parser/dispatch vocabulary instead of comparing Go help prose.
        cli_text = text.split("\nSlash commands:\n", 1)[0]
        advertised_long = set(LONG_FLAG_RE.findall(cli_text))
        self.assertLessEqual(
            advertised_long,
            SUPPORTED_CHAT_LONG_FLAGS,
            f"chat --help advertises unknown flags: "
            f"{sorted(advertised_long - SUPPORTED_CHAT_LONG_FLAGS)}",
        )
        advertised_short = set(SHORT_FLAG_RE.findall(cli_text))
        self.assertLessEqual(
            advertised_short,
            SUPPORTED_CHAT_SHORT_FLAGS,
            f"chat --help advertises unknown short flags: "
            f"{sorted(advertised_short - SUPPORTED_CHAT_SHORT_FLAGS)}",
        )
        registered = registry_names(text)
        self.assertGreaterEqual(registered, {"stop", "clear", "share", "worktree", "mcp", "reload", "handover"})
        advertised_commands = set(SLASH_COMMAND_RE.findall(text))
        self.assertLessEqual(
            advertised_commands,
            registered,
            f"chat --help advertises unknown slash commands: "
            f"{sorted(advertised_commands - registered)}",
        )
        advertised_yaml = set(YAML_DOTTED_KEY_RE.findall(text)) - CODE_MODE_API_NAMES
        self.assertLessEqual(
            advertised_yaml,
            ALLOWED_YAML_KEYS,
            f"chat --help implies unknown YAML keys: "
            f"{sorted(advertised_yaml - ALLOWED_YAML_KEYS)}",
        )

        # Canonical naming still lives behind the existing saved-session
        # vocabulary; no new CLI/YAML switch is implied for it.
        lower = text.lower()
        for forbidden in (
            "--save",
            "--name",
            "--session-name",
            "--title",
            "--auto-title",
            "--autotitle",
            "sessions.name",
            "sessions.auto",
            "session_name",
            "auto_title",
            "save_name",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, lower)

        # Recovery and composer seams are described without importing Go's
        # unsupported help claims.
        flat = " ".join(text.split())
        self.assertRegex(flat, r"(?i)Ctrl\+J[^.]*newline")
        self.assertIn("Shift+Enter", text)
        self.assertRegex(flat, r"(?i)Tab[^.]*complet")
        self.assertRegex(flat, r"(?i)(?:Up/Down|arrows?)[^.]*recall")
        self.assertRegex(flat, r"(?i)Esc[^.]*cancel")
        self.assertRegex(
            flat,
            r"(?i)(?:typed-ahead|draft)[^.]*(?:stays|kept|preserved|retained)",
        )
        self.assertRegex(flat, r"(?i)(?:no|not|never)[^.]*(?:retry|retries|replay)")
        for unsupported in UNSUPPORTED_GO_HELP_TOKENS:
            with self.subTest(unsupported_help=unsupported):
                self.assertNotIn(unsupported, lower)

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
            registered = registry_names(self.run_cli("chat", "--help").stdout.decode())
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
            self.assertLessEqual(set(SLASH_COMMAND_RE.findall(filtered)), registered)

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
            self.assertLessEqual(set(SLASH_COMMAND_RE.findall(flat_help)), registered)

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
