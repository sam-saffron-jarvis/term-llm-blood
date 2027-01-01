#!/usr/bin/env python3
"""Disabled session mode: python3 -B tests/session/test_history_disabled.py ./term-llm.

Real successful asks without session opt-in, and with --no-session plus an
explicit path, must leave no database, rollback journal/sidecar, or Go default
data tree. Disabled sessions reads and writes aimed at a private synthetic
sentinel must reject or complete normally without changing its bytes or mode.
All state lives under a temporary HOME/XDG/cwd tree and a loopback provider.
"""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from test_ask import assistant_text_response, mock_openai_server


BINARY = None
TIMEOUT = 10
PROMPT = "Summarize the private synthetic disabled-session check."
REPLY = "Synthetic disabled-mode reply."
SENTINEL = (
    b"blood-n01-disabled-sentinel: private synthetic bytes that no disabled "
    b"read or write may touch\n"
)
SIDECARS = ("-journal", "-wal", "-shm")


class DisabledSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-n01-disabled-")
        self.root = Path(tmp.name)
        # addCleanup is LIFO: tmp.cleanup() runs first, then assert_removed.
        self.addCleanup(self.assert_removed, self.root)
        self.addCleanup(tmp.cleanup)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.data = self.root / "data"
        self.state = self.root / "state"
        self.cache = self.root / "cache"
        self.tmpdir = self.root / "tmp"
        self.cwd = self.root / "work"
        for path in (self.home, self.xdg, self.tmpdir, self.cwd):
            path.mkdir(parents=True)
        self.config = self.xdg / "term-llm" / "config.yaml"
        self.config.parent.mkdir(parents=True)
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "XDG_DATA_HOME": str(self.data),
            "XDG_STATE_HOME": str(self.state),
            "XDG_CACHE_HOME": str(self.cache),
            "TMPDIR": str(self.tmpdir),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
        }

    def assert_removed(self, root):
        self.assertFalse(root.exists(), f"synthetic HOME/XDG tree left behind: {root}")

    def write_config(self, server):
        self.config.write_text(
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    model: fixture\n"
            f"    base_url: {server.base_url}\n",
            encoding="utf-8",
        )
        self.config.chmod(0o600)

    def cli(self, *args, env=None):
        try:
            return subprocess.run(
                [str(BINARY), *args],
                cwd=self.cwd,
                env=self.env if env is None else env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {TIMEOUT}s")

    def tree(self):
        return sorted(
            path.relative_to(self.root).as_posix() + ("/" if path.is_dir() else "")
            for path in self.root.rglob("*")
        )

    def make_sentinel(self, directory, name):
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        path = directory / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, SENTINEL)
        finally:
            os.close(fd)
        path.chmod(0o600)
        return path

    def sentinel_state(self, path):
        info = path.stat()
        return (
            path.read_bytes(),
            stat.S_IMODE(info.st_mode),
            info.st_size,
            info.st_mtime_ns,
            info.st_ino,
        )

    def assert_no_db_or_sidecars(self, path):
        for suffix in ("", *SIDECARS):
            candidate = Path(str(path) + suffix)
            self.assertFalse(candidate.exists(), f"unexpected session storage: {candidate}")

    def assert_no_sidecars(self, path):
        for suffix in SIDECARS:
            candidate = Path(str(path) + suffix)
            self.assertFalse(candidate.exists(), f"unexpected session sidecar: {candidate}")

    def assert_no_default_trees(self):
        self.assertFalse((self.home / ".local").exists(), "Go default home data tree exists")
        self.assertFalse((self.data / "term-llm").exists(), "Go XDG data tree exists")
        self.assertFalse((self.state / "term-llm").exists(), "state tree exists")

    def assert_no_storage(self):
        for path in self.root.rglob("*"):
            self.assertNotEqual(path.name, "sessions.db", path)
            self.assertFalse(path.name.endswith(SIDECARS), path)
        self.assert_no_default_trees()

    def ask(self, server, args, env=None):
        before = len(server.requests)
        proc = self.cli(*args, env=env)
        self.assertEqual(proc.returncode, 0, (args, proc.stdout, proc.stderr))
        self.assertEqual(proc.stdout, REPLY.encode("utf-8") + b"\n")
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(server.errors, [])
        self.assertEqual(len(server.requests), before + 1, args)
        request = server.requests[-1]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.path, "/v1/chat/completions")
        self.assertIsInstance(request.json_body, dict, request.raw_body)
        messages = request.json_body.get("messages")
        self.assertIsInstance(messages, list, messages)
        self.assertTrue(
            any(
                message.get("role") == "user"
                and PROMPT in str(message.get("content", ""))
                for message in messages
            ),
            messages,
        )

    def test_config_vetoes_explicit_storage_but_never_selects_a_path(self):
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            base = self.config.read_text(encoding="utf-8")
            baseline = self.cli("config", "show")
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            explicit = self.cwd / "explicit.db"
            configured = self.cwd / "configured.db"
            self.config.write_text(base + "sessions: {enabled: false, path: configured.db}\n",
                                   encoding="utf-8")
            before = self.tree()
            self.ask(server, ("ask", "--session-db", str(explicit), PROMPT))
            traffic = len(server.requests)
            for query in (("list",), ("show", "#1"), ("search", "synthetic")):
                result = self.cli("--session-db", str(explicit), "sessions", *query)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"session storage is disabled", result.stderr)
            self.assertEqual(len(server.requests), traffic)
            self.assertEqual(self.tree(), before)
            self.assert_no_db_or_sidecars(explicit)
            self.assert_no_db_or_sidecars(configured)

            self.config.write_text(base + "sessions: {enabled: true, path: configured.db}\n",
                                   encoding="utf-8")
            same_config = self.cli("config", "show")
            self.assertEqual(same_config.returncode, 0, same_config.stderr)
            self.assertEqual(same_config.stdout, baseline.stdout)
            self.ask(server, ("ask", PROMPT))
            self.assertEqual(self.tree(), before)
            self.ask(server, ("ask", "--session-db", str(explicit), PROMPT))
            self.assertTrue(explicit.is_file())
            self.assert_no_db_or_sidecars(configured)
            self.assert_no_default_trees()

            # Public config is still read for the veto, but no provider is selected.
            self.config.write_text("default_provider: unsupported\n"
                                   "providers: {ollama: {base_url: invalid}}\n",
                                   encoding="utf-8")
            traffic = len(server.requests)
            result = self.cli("--session-db", str(explicit), "sessions", "show", "#1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(REPLY.encode(), result.stdout)
            self.assertEqual(len(server.requests), traffic)

    def test_ask_without_opt_in_creates_no_session_storage(self):
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before = self.tree()
            self.ask(server, ("ask", PROMPT))
            self.assertEqual(self.tree(), before, "ask created files without session opt-in")
            self.assert_no_storage()

    def test_ask_without_opt_in_without_xdg_data_home_creates_no_go_default_tree(self):
        env = {key: value for key, value in self.env.items() if key != "XDG_DATA_HOME"}
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before = self.tree()
            self.ask(server, ("ask", PROMPT), env=env)
            self.assertEqual(self.tree(), before)
            self.assertFalse((self.home / ".local").exists(), "created ~/.local/share/term-llm")
            self.assertFalse((self.home / ".config").exists(), "created ~/.config/term-llm")
            self.assert_no_storage()

    def test_ask_with_no_session_or_blank_path_creates_no_storage(self):
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before = self.tree()
            cases = (
                ("no-session after command", ("ask", "--no-session", PROMPT)),
                ("no-session before command", ("--no-session", "ask", PROMPT)),
                ("no-session false without path", ("ask", "--no-session=false", PROMPT)),
                ("blank equals path", ("ask", "--session-db=", PROMPT)),
                ("blank split path", ("ask", "--session-db", "", PROMPT)),
            )
            for label, args in cases:
                with self.subTest(case=label):
                    self.ask(server, args)
                    self.assertEqual(self.tree(), before, label)
            self.assert_no_storage()

    def test_ask_with_explicit_path_and_no_session_creates_no_storage(self):
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            parent = self.root / "store"
            parent.mkdir(mode=0o700)
            parent.chmod(0o700)
            path = parent / "sessions.db"
            missing = self.root / "missing-parent" / "sessions.db"
            before = self.tree()
            cases = (
                (
                    "path then no-session",
                    ("ask", "--session-db", str(path), "--no-session", PROMPT),
                ),
                (
                    "no-session then path",
                    ("ask", "--no-session", "--session-db", str(path), PROMPT),
                ),
                (
                    "equals path then no-session",
                    ("ask", f"--session-db={path}", "--no-session", PROMPT),
                ),
                (
                    "before command path then no-session",
                    ("--session-db", str(path), "--no-session", "ask", PROMPT),
                ),
                (
                    "before command no-session then path",
                    ("--no-session", f"--session-db={path}", "ask", PROMPT),
                ),
                (
                    "missing parent",
                    ("ask", "--session-db", str(missing), "--no-session", PROMPT),
                ),
            )
            for label, args in cases:
                with self.subTest(case=label):
                    self.ask(server, args)
                    self.assert_no_db_or_sidecars(path)
                    self.assert_no_db_or_sidecars(missing)
                    self.assertEqual(list(parent.iterdir()), [], label)
                    self.assertFalse(missing.parent.exists(), label)
                    self.assertEqual(self.tree(), before, label)
            self.assert_no_storage()

    def test_ask_with_private_sentinel_and_no_session_leaves_it_unchanged(self):
        sentinel = self.make_sentinel(self.root / "private", "sessions.db")
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before_tree = self.tree()
            before_state = self.sentinel_state(sentinel)
            cases = (
                (
                    "after command path then no-session",
                    ("ask", "--session-db", str(sentinel), "--no-session", PROMPT),
                ),
                (
                    "after command no-session then path",
                    ("ask", "--no-session", "--session-db", str(sentinel), PROMPT),
                ),
                (
                    "equals path then no-session",
                    ("ask", f"--session-db={sentinel}", "--no-session", PROMPT),
                ),
                (
                    "before command path then no-session",
                    ("--session-db", str(sentinel), "--no-session", "ask", PROMPT),
                ),
                (
                    "before command no-session then path",
                    ("--no-session", "--session-db", str(sentinel), "ask", PROMPT),
                ),
            )
            for label, args in cases:
                with self.subTest(case=label):
                    self.ask(server, args)
                    self.assertEqual(self.sentinel_state(sentinel), before_state, label)
                    self.assertEqual(sentinel.read_bytes(), SENTINEL, label)
                    self.assertEqual(stat.S_IMODE(sentinel.stat().st_mode), 0o600, label)
                    self.assert_no_sidecars(sentinel)
                    self.assertEqual(self.tree(), before_tree, label)
            self.assert_no_default_trees()

    def test_disabled_sessions_reads_fail_and_leave_sentinel_unchanged(self):
        sentinel = self.make_sentinel(self.root / "private", "sessions.db")
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before_tree = self.tree()
            before_state = self.sentinel_state(sentinel)
            cases = (
                ("default list without opt-in", ("sessions",), True),
                ("list without opt-in", ("sessions", "list"), True),
                ("show without opt-in", ("sessions", "show", "1"), True),
                ("search without opt-in", ("sessions", "search", "needle"), True),
                (
                    "disabled list explicit path",
                    ("sessions", "list", "--session-db", str(sentinel), "--no-session"),
                    False,
                ),
                (
                    "disabled list no-session first",
                    ("sessions", "list", "--no-session", "--session-db", str(sentinel)),
                    False,
                ),
                (
                    "disabled list equals path",
                    ("sessions", "list", f"--session-db={sentinel}", "--no-session"),
                    False,
                ),
                (
                    "disabled list before command",
                    ("--session-db", str(sentinel), "--no-session", "sessions", "list"),
                    False,
                ),
                (
                    "disabled show json",
                    ("sessions", "show", "--json", "1", "--no-session",
                     "--session-db", str(sentinel)),
                    False,
                ),
                (
                    "disabled search",
                    ("sessions", "search", "--no-session", "--session-db",
                     str(sentinel), "needle"),
                    False,
                ),
                ("no-session alone", ("sessions", "list", "--no-session"), False),
                ("blank path", ("sessions", "list", "--session-db="), True),
            )
            for label, args, explain_opt_in in cases:
                with self.subTest(case=label):
                    proc = self.cli(*args)
                    self.assertGreater(
                        proc.returncode, 0, (args, proc.returncode, proc.stderr)
                    )
                    self.assertEqual(proc.stdout, b"", args)
                    self.assertIn(b"session storage is disabled", proc.stderr, args)
                    if explain_opt_in:
                        lowered = proc.stderr.lower()
                        self.assertTrue(
                            b"--session-db" in lowered
                            or b"opt-in" in lowered
                            or b"opt in" in lowered
                            or b"sessions.enabled" in lowered,
                            (args, proc.stderr),
                        )
                    for private in (
                        str(sentinel).encode("utf-8"),
                        str(self.config).encode("utf-8"),
                        b"needle",
                    ):
                        self.assertNotIn(private, proc.stderr, args)
                    self.assertEqual(server.requests, [], args)
                    self.assertEqual(server.errors, [], args)
                    self.assertEqual(self.sentinel_state(sentinel), before_state, args)
                    self.assertEqual(sentinel.read_bytes(), SENTINEL, args)
                    self.assertEqual(stat.S_IMODE(sentinel.stat().st_mode), 0o600, args)
                    self.assert_no_sidecars(sentinel)
                    self.assertEqual(self.tree(), before_tree, args)
                    self.assert_no_default_trees()

    def test_disabled_ask_leaves_existing_go_default_sentinel_untouched(self):
        default_store = self.make_sentinel(self.data / "term-llm", "sessions.db")
        with mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        ) as server:
            self.write_config(server)
            before_tree = self.tree()
            before_state = self.sentinel_state(default_store)
            self.ask(server, ("ask", PROMPT))
            self.assertEqual(self.sentinel_state(default_store), before_state)
            self.assertEqual(default_store.read_bytes(), SENTINEL)
            self.assertEqual(stat.S_IMODE(default_store.stat().st_mode), 0o600)
            self.assert_no_sidecars(default_store)
            self.assertEqual(self.tree(), before_tree)
            before_requests = len(server.requests)
            proc = self.cli("sessions", "list")
            self.assertGreater(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")
            self.assertIn(b"session storage is disabled", proc.stderr)
            self.assertEqual(len(server.requests), before_requests, "provider contacted")
            self.assertEqual(self.sentinel_state(default_store), before_state)
            self.assert_no_sidecars(default_store)
            self.assertEqual(self.tree(), before_tree)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"usage: python3 -B {sys.argv[0]} ./term-llm [unittest options]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
