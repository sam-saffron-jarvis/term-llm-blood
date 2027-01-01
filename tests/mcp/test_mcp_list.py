#!/usr/bin/env python3
"""Offline MCP config discovery/list checks: python3 -B tests/mcp/test_mcp_list.py ./term-llm.

Uses only isolated temporary HOME/XDG directories. Server entries point at a
sentinel script that would leave a marker if executed, so starting a server
during list/path is detected. Secret-looking args, env, URL, and header values
must never appear in output.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY: Path | None = None
TIMEOUT = 10

ARG_SECRET = "arg-secret-SHOULD-NOT-APPEAR"
ENV_KEY = "SYNTHETIC_API_KEY"
ENV_SECRET = "env-secret-SHOULD-NOT-APPEAR"
URL_SECRET = "url-secret-SHOULD-NOT-APPEAR"
HEADER_KEY = "Authorization"
HEADER_SECRET = "header-secret-SHOULD-NOT-APPEAR"


class McpListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="term-llm-mcp-list-")
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.home = self.cwd / "home"
        self.xdg = self.cwd / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.marker = self.cwd / "SERVER-STARTED"
        self.sentinel = self.cwd / "sentinel-server.py"
        self.sentinel.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            f"pathlib.Path({str(self.marker)!r}).write_text('started', encoding='utf-8')\n"
            "sys.exit(3)\n",
            encoding="utf-8",
        )
        self.sentinel.chmod(0o755)
        # Whitelist the environment; never inherit caller settings or services.
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "BLOOD_BASE_URL": "http://127.0.0.1:1/v1",
        }

    def config_paths(self):
        return (
            self.xdg / "term-llm" / "mcp.json",
            self.home / ".config" / "term-llm" / "mcp.json",
        )

    def write_config(self, path: Path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")

    def sample_config(self):
        return {
            "servers": {
                "demo": {
                    "command": str(self.sentinel),
                    "args": ["--token", ARG_SECRET],
                    "env": {ENV_KEY: ENV_SECRET},
                },
                "web": {
                    "type": "http",
                    "url": f"https://127.0.0.1:9/mcp?token={URL_SECRET}",
                    "headers": {HEADER_KEY: f"Bearer {HEADER_SECRET}"},
                },
            }
        }

    def run_cli(self, *args, env=None):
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

    def assert_no_secrets(self, output: bytes, context: str):
        text = output.decode("utf-8", "replace")
        for label, secret in (
            ("arg", ARG_SECRET),
            ("env key", ENV_KEY),
            ("env value", ENV_SECRET),
            ("url", URL_SECRET),
            ("url host", "https://127.0.0.1:9"),
            ("header key", HEADER_KEY),
            ("header value", HEADER_SECRET),
        ):
            with self.subTest(context=context, secret=label):
                self.assertNotIn(secret, text)

    def assert_not_started(self):
        if self.marker.exists():
            self.fail(f"list/path started a configured server: {self.marker.read_text()}")

    def test_path_uses_isolated_xdg_configuration_directory(self):
        expected = self.xdg / "term-llm" / "mcp.json"
        proc = self.run_cli("mcp", "path")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(proc.stdout.decode().strip(), str(expected))
        self.assertNotIn(str(self.home / ".config"), proc.stdout.decode())
        self.assertNotIn(str(Path.home()), proc.stdout.decode())
        self.assert_no_secrets(proc.stdout + proc.stderr, "mcp path xdg")
        self.assert_not_started()

    def test_path_falls_back_to_isolated_home(self):
        env = dict(self.env)
        env.pop("XDG_CONFIG_HOME")
        expected = self.home / ".config" / "term-llm" / "mcp.json"
        proc = self.run_cli("mcp", "path", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(proc.stdout.decode().strip(), str(expected))
        self.assert_no_secrets(proc.stdout + proc.stderr, "mcp path home")
        self.assert_not_started()

    def test_list_reads_xdg_config_and_hides_secrets(self):
        self.write_config(self.config_paths()[0], self.sample_config())
        proc = self.run_cli("mcp", "list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.decode("utf-8", "replace")
        for name in ("demo", "web"):
            with self.subTest(name=name):
                self.assertIn(name, out)
        self.assert_no_secrets(proc.stdout + proc.stderr, "mcp list xdg")
        self.assert_not_started()

        # Positive control: the same redaction assertions run over the fixture
        # file ourselves, proving the secrets really are present in the config.
        raw = self.config_paths()[0].read_text(encoding="utf-8")
        for secret in (ARG_SECRET, ENV_SECRET, URL_SECRET, HEADER_SECRET):
            self.assertIn(secret, raw)

    def test_list_reads_home_config_when_xdg_unset(self):
        self.write_config(self.config_paths()[1], self.sample_config())
        env = dict(self.env)
        env.pop("XDG_CONFIG_HOME")
        proc = self.run_cli("mcp", "list", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.decode("utf-8", "replace")
        for name in ("demo", "web"):
            with self.subTest(name=name):
                self.assertIn(name, out)
        self.assert_no_secrets(proc.stdout + proc.stderr, "mcp list home")
        self.assert_not_started()

    def test_list_empty_configuration_succeeds_without_starting_servers(self):
        # Neither XDG nor HOME config exists. Both must stay untouched.
        proc = self.run_cli("mcp", "list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assert_no_secrets(proc.stdout, "mcp list empty")
        self.assert_not_started()
        for path in self.config_paths():
            self.assertFalse(path.exists(), f"mcp list wrote config: {path}")

    def test_list_ignores_malformed_other_location(self):
        # A broken config in HOME must not affect XDG discovery.
        self.write_config(self.config_paths()[1], "{not valid json")
        self.write_config(self.config_paths()[0], self.sample_config())
        proc = self.run_cli("mcp", "list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.decode("utf-8", "replace")
        self.assertIn("demo", out)
        self.assert_no_secrets(proc.stdout + proc.stderr, "mcp list xdg priority")
        self.assert_not_started()

    def test_malformed_config_fails_without_leaking_contents(self):
        broken = f'{{"servers": {{"demo": {{"command": "{ARG_SECRET}"'  # truncated
        self.write_config(self.config_paths()[0], broken)
        proc = self.run_cli("mcp", "list")
        self.assertGreater(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, b"")
        self.assertTrue(proc.stderr.strip(), proc)
        self.assertNotIn(ARG_SECRET.encode(), proc.stderr)
        self.assert_no_secrets(proc.stderr, "mcp list malformed")
        self.assert_not_started()


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
