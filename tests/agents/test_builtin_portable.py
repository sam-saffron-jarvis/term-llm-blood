#!/usr/bin/env python3
"""Portable built-in developer checks.

Usage: python3 -B tests/agents/test_builtin_portable.py /absolute/path/to/term-llm

Copies only the executable into an otherwise empty HOME, then runs developer
metadata and synthetic loopback chat/ask from temporary directories that hold
no checkout, sources, or generated files.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

BINARY: Path | None = None

# Alphabetical order of the 19 Go built-in agent keys.
BUILTIN_KEYS = (
    "active-review",
    "agent-builder",
    "artist",
    "changelog",
    "codebase",
    "commit-message",
    "contain",
    "developer",
    "editor",
    "extension-builder",
    "extension-reviewer",
    "file-organizer",
    "planner",
    "reviewer",
    "shell",
    "sysadmin",
    "video-editor",
    "web-researcher",
    "widget-builder",
)

DEVELOPER_DESCRIPTION = "Implement code changes, fixes, and features"
DEVELOPER_PREFIX = "You are a developer agent"
DEVELOPER_MISSION = (
    "Implement code changes, fixes, and features based on requirements or feedback provided to you."
)
TEMPLATE_MARKER = "{{git_repo}}"
CHAT_PROMPT = "portable chat check"
CHAT_REPLY = "PORTABLE-CHAT-REPLY"
ASK_REPLY = "PORTABLE-ASK-REPLY"


def _system_prompt(test, request):
    messages = request.get("messages")
    test.assertIsInstance(messages, list, request)
    system = [m.get("content") for m in messages if m.get("role") == "system"]
    test.assertEqual(len(system), 1, request)
    content = system[0]
    test.assertIsInstance(content, str, request)
    return content


def _assert_developer_prompt(test, content):
    test.assertIn(DEVELOPER_PREFIX, content)
    test.assertIn(DEVELOPER_MISSION, content)
    test.assertNotIn(TEMPLATE_MARKER, content)


@contextlib.contextmanager
def _fixture_binary(path):
    """Point the shared Chat/Ask fixtures at the copied standalone binary."""
    original = sys.argv[1]
    sys.argv[1] = str(path)
    try:
        yield
    finally:
        sys.argv[1] = original


class PortableDeveloperTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(BINARY)
        temp = tempfile.TemporaryDirectory(prefix="portable-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve(strict=True)
        self.home = self.root / "home"
        self.cwd = self.root / "cwd"
        self.xdg = self.root / "xdg"
        for directory in (self.home, self.cwd, self.xdg):
            directory.mkdir()
        # Copy the executable alone: no checkout, fixtures, or generated data.
        self.binary = self.home / "term-llm"
        shutil.copy2(BINARY, self.binary)
        self.assertFalse(self.binary.is_symlink())
        self.assertTrue(os.access(self.binary, os.X_OK))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["cwd", "home", "xdg"])
        self.assertEqual([p.name for p in self.home.iterdir()], ["term-llm"])
        self.assertEqual(list(self.cwd.iterdir()), [])
        self.assertEqual(list(self.xdg.iterdir()), [])

    def _env(self):
        return {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "SHELL": "/bin/sh",
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }

    def _metadata(self, *args):
        return subprocess.run(
            [str(self.binary), *args],
            cwd=str(self.cwd),
            env=self._env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=6,
        )

    def test_builtin_listing_is_complete_sorted_and_portable(self):
        proc = self._metadata("agents", "--builtin")
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, b"")
        self.assertTrue(proc.stdout.endswith(b"\n"), proc.stdout)
        text = proc.stdout.decode("utf-8")
        self.assertIn(DEVELOPER_DESCRIPTION, text)
        positions = []
        for key in BUILTIN_KEYS:
            match = re.search(r"(?m)^[ \t]*" + re.escape(key) + r"(?=[ \t(]|$)", text)
            self.assertIsNotNone(match, (key, text))
            positions.append(match.start())
        self.assertEqual(positions, sorted(positions), text)

    def test_show_developer_metadata_is_rendered(self):
        proc = self._metadata("agents", "show", "developer")
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, b"")
        self.assertTrue(proc.stdout.endswith(b"\n"), proc.stdout)
        text = proc.stdout.decode("utf-8")
        self.assertIn("Agent: developer", text)
        self.assertIn("Source: builtin", text)
        self.assertIn("Description: " + DEVELOPER_DESCRIPTION, text)
        self.assertIn(DEVELOPER_PREFIX, text)
        self.assertIn(DEVELOPER_MISSION, text)
        self.assertNotIn(TEMPLATE_MARKER, text)

    def test_chat_developer_uses_embedded_prompt(self):
        from chat_driver import Chat

        with _fixture_binary(self.binary):
            with Chat(
                args=("@developer",),
                turns=[[CHAT_REPLY]],
                env={"HOME": str(self.home)},
            ) as chat:
                chat.send(CHAT_PROMPT + "\r")
                chat.expect(CHAT_REPLY, timeout=5)
                self.assertEqual(chat.quit(), 0)
                self.assertEqual(len(chat.requests), 1, chat.requests)
                request = chat.requests[0]
                self.assertEqual(request.get("model"), "fixture", request)
                _assert_developer_prompt(self, _system_prompt(self, request))

    def test_ask_developer_uses_embedded_prompt(self):
        from ask_driver import Ask

        with _fixture_binary(self.binary):
            with Ask(
                args=("@developer",),
                turns=[[ASK_REPLY]],
                env={"HOME": str(self.home)},
            ) as ask:
                self.assertEqual(ask.finish(), 0, (ask.stdout, ask.stderr))
                self.assertIn(ASK_REPLY.encode(), ask.stdout)
                # Pinned Go passes the profile's search setting through Ask
                # preparation to the engine request (app/ask/runtime.go:18).
                self.assertEqual(ask.stderr, b"")
                self.assertEqual(len(ask.requests), 1, ask.requests)
                request = ask.requests[0]
                tools = {entry["function"]["name"] for entry in request["tools"]}
                self.assertTrue({"web_search", "read_url"} <= tools, tools)
                self.assertEqual(request.get("model"), "fixture", request)
                _assert_developer_prompt(self, _system_prompt(self, request))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm [unittest args...]")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    # Keep sys.argv[1] intact: chat_driver/ask_driver resolve it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
