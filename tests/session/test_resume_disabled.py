#!/usr/bin/env python3
"""Resume-disabled guardrails: python3 -B tests/session/test_resume_disabled.py ./term-llm.

Explicit resume without session opt-in, with --no-session, or with
sessions.enabled false must fail before any provider POST, configured MCP
start, attachment read, or session database creation. sessions.path alone
never opts in. All state lives under a temporary HOME/XDG/cwd tree and
synthetic IPv4 loopback servers.
"""

import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

from test_ask import assistant_text_response, mock_openai_server
from test_mcp_http import SyntheticMcpHttp


BINARY = None
TIMEOUT = 10
PROMPT = "Summarize the synthetic resume-disabled check."
SEED_PROMPT = "Seed a temporary saved transcript for the disabled-resume check."
REPLY = "Synthetic resume-disabled reply."
DISABLED = b"session storage is disabled; cannot resume"
SIDECARS = ("-journal", "-wal", "-shm")


class ResumeDisabledTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-resume-disabled-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.data = self.root / "data"
        self.state = self.root / "state"
        self.cache = self.root / "cache"
        self.tmpdir = self.root / "tmp"
        self.cwd = self.root / "work"
        for path in (self.home, self.xdg, self.tmpdir, self.cwd):
            path.mkdir(parents=True)
        self.config_dir = self.xdg / "term-llm"
        self.config_dir.mkdir(parents=True)
        self.config = self.config_dir / "config.yaml"

        self._model_cm = mock_openai_server(
            lambda _index, _request: (200, assistant_text_response(REPLY))
        )
        self.model = self._model_cm.__enter__()
        self.addCleanup(self._model_cm.__exit__, None, None, None)

        self.mcp = SyntheticMcpHttp()
        self.addCleanup(self.mcp.close)
        (self.config_dir / "mcp.json").write_text(
            json.dumps(
                {
                    "servers": {
                        "demo": {"type": "http", "url": self.mcp.url},
                    }
                }
            ),
            encoding="utf-8",
        )

        self.base_config = (
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    model: fixture\n"
            f"    base_url: {self.model.base_url}\n"
        )
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "XDG_DATA_HOME": str(self.data),
            "XDG_STATE_HOME": str(self.state),
            "XDG_CACHE_HOME": str(self.cache),
            "TMPDIR": str(self.tmpdir),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "TERM": "xterm-256color",
            "SHELL": "/bin/sh",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        self.write_config()

    def write_config(self, sessions_yaml=""):
        self.config.write_text(self.base_config + sessions_yaml, encoding="utf-8")
        self.config.chmod(0o600)

    @staticmethod
    def sessions_yaml(enabled=None, path=None):
        lines = ["sessions:"]
        if enabled is not None:
            lines.append(f"  enabled: {enabled}")
        if path is not None:
            lines.append(f"  path: {path}")
        return "\n".join(lines) + "\n"

    def tree(self):
        return sorted(
            path.relative_to(self.root).as_posix() + ("/" if path.is_dir() else "")
            for path in self.root.rglob("*")
        )

    def path_state(self, path):
        info = path.stat()
        return (
            path.read_bytes(),
            stat.S_IMODE(info.st_mode),
            info.st_size,
            info.st_mtime_ns,
            info.st_ino,
        )

    def assert_no_db_or_sidecars(self, path, label=""):
        for suffix in ("", *SIDECARS):
            candidate = Path(str(path) + suffix)
            self.assertFalse(
                candidate.exists(), f"unexpected session storage: {candidate} ({label})"
            )

    def assert_no_sidecars(self, path, label=""):
        for suffix in SIDECARS:
            candidate = Path(str(path) + suffix)
            self.assertFalse(
                candidate.exists(), f"unexpected session sidecar: {candidate} ({label})"
            )

    def assert_no_default_trees(self):
        for path in (
            self.home / ".local",
            self.home / ".config" / "term-llm",
            self.data / "term-llm",
            self.state / "term-llm",
        ):
            self.assertFalse(path.exists(), f"default state tree created: {path}")

    def run_cli(self, *args, timeout=TIMEOUT):
        try:
            return subprocess.run(
                [str(BINARY), *args],
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {timeout}s")

    def run_pty(self, *args, timeout=TIMEOUT):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        proc = subprocess.Popen(
            [str(BINARY), *args],
            cwd=str(self.cwd),
            env=self.env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
        )
        os.close(slave)
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            while True:
                if select.select([master], [], [], 0.02)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        chunk = b""
                    if chunk:
                        output.extend(chunk)
                    elif proc.poll() is not None:
                        break
                if proc.poll() is not None:
                    while select.select([master], [], [], 0)[0]:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError:
                            break
                        if not chunk:
                            break
                        output.extend(chunk)
                    break
                if time.monotonic() >= deadline:
                    proc.kill()
                    proc.wait()
                    self.fail(f"{args!r} did not exit within {timeout}s: {bytes(output)!r}")
        finally:
            os.close(master)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        return proc.returncode, bytes(output)

    def assert_probes_live(self):
        # The model endpoint and configured MCP server are real loopback
        # targets; silence during a disabled resume therefore means no request.
        before_model = len(self.model.requests)
        probe = self.run_cli("ask", "--no-session", "Synthetic probe question.")
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(probe.stderr, b"")
        self.assertEqual(probe.stdout, REPLY.encode("utf-8") + b"\n\n")
        self.assertEqual(len(self.model.requests), before_model + 1)
        self.assertEqual(self.model.errors, [])

        before_mcp = len(self.mcp.requests)
        probe = self.run_cli("mcp", "run", "demo", "add", "a=35", "b=7")
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(probe.stdout, b"42\n")
        self.assertEqual(probe.stderr, b"")
        self.assertGreater(len(self.mcp.requests), before_mcp)
        self.assertEqual(self.mcp.errors, [])
        self.assertEqual(self.mcp.violations, [])

    def seed_db(self, path, prompt=SEED_PROMPT):
        before = len(self.model.requests)
        proc = self.run_cli("ask", "--session-db", str(path), prompt)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(proc.stdout, REPLY.encode("utf-8") + b"\n\n")
        self.assertEqual(len(self.model.requests), before + 1)
        self.assertTrue(path.is_file(), f"seed ask did not create {path}")
        return self.path_state(path)

    def assert_no_side_effects(
        self,
        *,
        model_before,
        mcp_before,
        tree_before,
        absent_paths=(),
        unchanged_paths=None,
        label="",
    ):
        self.assertEqual(len(self.model.requests), model_before, label)
        self.assertEqual(self.model.errors, [], label)
        self.assertEqual(len(self.mcp.requests), mcp_before, label)
        self.assertEqual(self.mcp.errors, [], label)
        self.assertEqual(self.mcp.violations, [], label)
        for path in absent_paths:
            self.assert_no_db_or_sidecars(path, label)
        for path, state in (unchanged_paths or {}).items():
            self.assert_no_sidecars(path, label)
            self.assertEqual(self.path_state(path), state, f"{path} changed ({label})")
        self.assert_no_default_trees()
        self.assertEqual(self.tree(), tree_before, f"filesystem changed ({label})")

    def assert_disabled_ask(self, args, label, absent_paths=(), unchanged_paths=None):
        before_model = len(self.model.requests)
        before_mcp = len(self.mcp.requests)
        before_tree = self.tree()
        proc = self.run_cli(*args)
        self.assertGreater(proc.returncode, 0, f"{label}: {proc.stdout!r} {proc.stderr!r}")
        self.assertEqual(proc.stdout, b"", f"{label}: failure wrote stdout {proc.stdout!r}")
        self.assertIn(DISABLED, proc.stderr, f"{label}: {proc.stderr!r}")
        self.assert_no_side_effects(
            model_before=before_model,
            mcp_before=before_mcp,
            tree_before=before_tree,
            absent_paths=absent_paths,
            unchanged_paths=unchanged_paths,
            label=label,
        )
        return proc

    def assert_disabled_chat(self, args, label, absent_paths=(), unchanged_paths=None):
        before_model = len(self.model.requests)
        before_mcp = len(self.mcp.requests)
        before_tree = self.tree()
        code, output = self.run_pty(*args)
        self.assertGreater(code, 0, f"{label}: {output!r}")
        self.assertIn(DISABLED, output, f"{label}: {output!r}")
        self.assertNotIn(b"\x1b[?1049h", output, f"{label}: entered alternate screen")
        self.assertNotIn(b"\x1b[?25l", output, f"{label}: hid cursor")
        self.assert_no_side_effects(
            model_before=before_model,
            mcp_before=before_mcp,
            tree_before=before_tree,
            absent_paths=absent_paths,
            unchanged_paths=unchanged_paths,
            label=label,
        )
        return code, output

    def test_ask_no_session_rejects_resume_before_io(self):
        self.assert_probes_live()
        self.write_config()
        missing_attachment = self.cwd / "missing-attachment.txt"
        cases = (
            ("long bare", ("ask", "--no-session", "--resume", PROMPT)),
            ("short bare", ("ask", "--no-session", "-r", PROMPT)),
            ("long attached", ("ask", "--no-session", "--resume=#1", PROMPT)),
            ("short equals", ("ask", "--no-session", "-r=#1", PROMPT)),
            ("short latest again", ("ask", "--no-session", "-r", "-r=", PROMPT)),
            ("blank selector", ("ask", "--no-session", "--resume=   ", PROMPT)),
            ("mcp selected", ("ask", "--no-session", "--mcp", "demo", "--resume=#1", PROMPT)),
            (
                "missing attachment",
                ("ask", "--no-session", "--resume=#1", "-f", str(missing_attachment), PROMPT),
            ),
            ("blank db equals", ("ask", "--no-session", "--session-db=", "--resume=#1", PROMPT)),
            ("blank db split", ("ask", "--no-session", "--session-db", "", "--resume=#1", PROMPT)),
            ("last flag occurrence", ("ask", "--no-session", "--resume=#2", "--resume", PROMPT)),
            (
                "option before resume",
                ("ask", "--no-session", "-m", "system prompt", "--resume=#1", PROMPT),
            ),
        )
        for label, args in cases:
            with self.subTest(case=label):
                self.assert_disabled_ask(args, label)

    def test_ask_sessions_path_respects_enabled_and_missing_store(self):
        self.assert_probes_live()
        configured = self.cwd / "configured.db"
        self.write_config()
        seeded_state = self.seed_db(configured)
        self.assertEqual(self.path_state(configured), seeded_state)

        # sessions.path is honoured when sessions are enabled (the default).
        self.write_config(self.sessions_yaml(path=configured))
        before_model = len(self.model.requests)
        resumed = self.run_cli("ask", "--resume=#1", PROMPT)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(len(self.model.requests), before_model + 1)
        wire = json.dumps(self.model.requests[-1].json_body)
        self.assertIn(SEED_PROMPT, wire)
        self.assertIn(PROMPT, wire)
        self.assert_no_default_trees()

        # When sessions.path points to an absent DB, resume fails cleanly without creating it.
        fresh = self.cwd / "path-only-fresh.db"
        self.write_config(self.sessions_yaml(path=fresh))
        before_model = len(self.model.requests)
        before_mcp = len(self.mcp.requests)
        before_tree = self.tree()
        missing = self.run_cli("ask", "--resume=#1", "--mcp", "demo", PROMPT)
        self.assertGreater(missing.returncode, 0, missing.stdout)
        self.assertEqual(missing.stdout, b"")
        self.assertIn(b"session not found", missing.stderr.lower(), missing.stderr)
        self.assert_no_side_effects(
            model_before=before_model,
            mcp_before=before_mcp,
            tree_before=before_tree,
            absent_paths=(fresh,),
            label="path only fresh",
        )

    def test_ask_no_session_veto_with_explicit_db_blocks_resume(self):
        self.assert_probes_live()
        explicit = self.cwd / "explicit-veto.db"
        self.write_config()
        cases = (
            (
                "veto after db with mcp",
                (
                    "ask",
                    "--session-db",
                    str(explicit),
                    "--no-session",
                    "--mcp",
                    "demo",
                    "--resume=#1",
                    PROMPT,
                ),
            ),
            (
                "veto before equals db",
                ("ask", "--no-session", f"--session-db={explicit}", "--resume", PROMPT),
            ),
            (
                "veto after resume",
                (
                    "ask",
                    f"--session-db={explicit}",
                    "--resume=#1",
                    "--no-session",
                    PROMPT,
                ),
            ),
            (
                "veto with short attached",
                (
                    "ask",
                    f"--session-db={explicit}",
                    "--no-session",
                    "-r=#1",
                    PROMPT,
                ),
            ),
            (
                "veto before command",
                (
                    "--no-session",
                    f"--session-db={explicit}",
                    "ask",
                    "--resume=#1",
                    PROMPT,
                ),
            ),
            (
                "split before command",
                (
                    "--session-db",
                    str(explicit),
                    "--no-session",
                    "ask",
                    "--resume",
                    PROMPT,
                ),
            ),
        )
        for label, args in cases:
            with self.subTest(case=label):
                self.assert_disabled_ask(args, label, absent_paths=(explicit,))

        self.write_config()
        saved_state = self.seed_db(explicit)
        existing_cases = (
            (
                "existing veto after db",
                (
                    "ask",
                    "--session-db",
                    str(explicit),
                    "--no-session",
                    "--mcp",
                    "demo",
                    "--resume=#1",
                    PROMPT,
                ),
            ),
            (
                "existing veto before db",
                ("ask", "--no-session", f"--session-db={explicit}", "--resume", PROMPT),
            ),
            (
                "existing veto before command",
                (
                    "--no-session",
                    "--session-db",
                    str(explicit),
                    "ask",
                    "--resume=#1",
                    PROMPT,
                ),
            ),
        )
        for label, args in existing_cases:
            with self.subTest(case=label):
                self.assert_disabled_ask(
                    args, label, unchanged_paths={explicit: saved_state}
                )

    def test_ask_sessions_enabled_false_blocks_resume_with_explicit_db(self):
        self.assert_probes_live()
        explicit = self.cwd / "enabled-false-explicit.db"
        configured = self.cwd / "enabled-false-configured.db"
        config_variants = (
            ("enabled false", self.sessions_yaml(enabled="false")),
            (
                "enabled false with path",
                self.sessions_yaml(enabled="false", path=configured),
            ),
        )
        cases = (
            (
                "explicit db with mcp",
                (
                    "ask",
                    "--session-db",
                    str(explicit),
                    "--mcp",
                    "demo",
                    "--resume=#1",
                    PROMPT,
                ),
            ),
            (
                "equals db and bare resume",
                ("ask", f"--session-db={explicit}", "--resume", PROMPT),
            ),
            (
                "short attached before command",
                ("--session-db", str(explicit), "ask", "-r=#1", PROMPT),
            ),
            ("without explicit db", ("ask", "--resume=#1", PROMPT)),
        )
        for config_label, config in config_variants:
            self.write_config(config)
            for case_label, args in cases:
                with self.subTest(config=config_label, case=case_label):
                    self.assert_disabled_ask(
                        args,
                        f"{config_label}/{case_label}",
                        absent_paths=(explicit, configured),
                    )

        self.write_config()
        saved_state = self.seed_db(explicit)
        self.write_config(self.sessions_yaml(enabled="false", path=configured))
        self.assert_disabled_ask(
            (
                "ask",
                "--session-db",
                str(explicit),
                "--mcp",
                "demo",
                "--resume=#1",
                PROMPT,
            ),
            "enabled false existing",
            absent_paths=(configured,),
            unchanged_paths={explicit: saved_state},
        )

    def test_chat_resume_disabled_variants_fail_before_tui_and_io(self):
        self.assert_probes_live()
        explicit = self.cwd / "chat-explicit.db"
        configured = self.cwd / "chat-configured.db"

        # Explicit --no-session variants without any DB path.
        self.write_config()
        no_session_cases = (
            (
                "long bare with prompt and mcp",
                ("chat", "--no-session", "--resume", "--mcp", "demo", "hello"),
            ),
            ("explicit selector with mcp", ("chat", "--no-session", "--mcp", "demo", "--resume=#1")),
            ("short attached with mcp", ("chat", "--no-session", "-r=#1", "--mcp", "demo")),
            ("short bare with prompt", ("chat", "--no-session", "-r", "hello", "--mcp", "demo")),
            ("blank selector", ("chat", "--no-session", "--resume=   ", "--mcp", "demo")),
            (
                "blank session db",
                ("chat", "--no-session", "--session-db=", "--mcp", "demo", "--resume=#1"),
            ),
        )
        for label, args in no_session_cases:
            with self.subTest(case=f"no-session/{label}"):
                self.assert_disabled_chat(args, f"no-session/{label}")

        # Seed configured DB for sessions.enabled: false checks below.
        self.write_config()
        configured_state = self.seed_db(configured)

        # Explicit --no-session veto with a valid transcript at the explicit path.
        self.write_config()
        explicit_state = self.seed_db(explicit)
        veto_cases = (
            (
                "veto after db",
                (
                    "chat",
                    "--session-db",
                    str(explicit),
                    "--no-session",
                    "--mcp",
                    "demo",
                    "--resume=#1",
                ),
            ),
            (
                "veto before command",
                (
                    "--no-session",
                    f"--session-db={explicit}",
                    "chat",
                    "--mcp",
                    "demo",
                    "--resume",
                ),
            ),
        )
        for label, args in veto_cases:
            with self.subTest(case=f"veto/{label}"):
                self.assert_disabled_chat(
                    args,
                    f"veto/{label}",
                    unchanged_paths={explicit: explicit_state},
                )

        # sessions.enabled false with explicit and configured paths.
        self.write_config(self.sessions_yaml(enabled="false", path=configured))
        disabled_cases = (
            (
                "config disabled explicit db",
                (
                    "chat",
                    "--session-db",
                    str(explicit),
                    "--mcp",
                    "demo",
                    "--resume=#1",
                ),
            ),
            (
                "config disabled bare",
                (
                    "chat",
                    f"--session-db={explicit}",
                    "--mcp",
                    "demo",
                    "--resume",
                ),
            ),
        )
        for label, args in disabled_cases:
            with self.subTest(case=f"enabled-false/{label}"):
                self.assert_disabled_chat(
                    args,
                    f"enabled-false/{label}",
                    unchanged_paths={
                        explicit: explicit_state,
                        configured: configured_state,
                    },
                )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"usage: python3 -B {sys.argv[0]} ./term-llm [unittest options]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
