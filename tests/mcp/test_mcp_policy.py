#!/usr/bin/env python3
"""MCP access policy denial: python3 -B tests/mcp/test_mcp_policy.py ./term-llm.

A synthetic config.yaml denies the configured demo server to every trusted
agent (`mcp.servers.demo.agents: []`). Both `mcp info` (which normally connects)
and `mcp run` must fail closed before starting the server, without leaking
connection details. All paths and settings are isolated temporary fixtures.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ARG_SECRET = "SYNTHETIC-POLICY-ARG-CANARY-7a31"
ENV_KEY = "DEMO_POLICY_TOKEN"
ENV_SECRET = "SYNTHETIC-POLICY-ENV-CANARY-4c82"
BINARY = None


class McpPolicyDenialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-policy-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.config = self.root / "config"
        self.cache = self.root / "cache"
        self.cwd = self.root / "cwd"
        self.tmp = self.root / "tmp"
        for directory in (self.home, self.config, self.cache, self.cwd, self.tmp):
            directory.mkdir()
        self.marker = self.root / "server-started"
        self.log = self.root / "inbound.jsonl"
        # A configured server that leaves a marker immediately if ever executed.
        self.sentinel = self.root / "sentinel-server.py"
        self.sentinel.write_text(
            "#!" + sys.executable + "\n"
            "import pathlib, sys\n"
            f"pathlib.Path({str(self.marker)!r}).write_text('started', encoding='utf-8')\n"
            "sys.exit(3)\n",
            encoding="utf-8",
        )
        self.sentinel.chmod(0o755)

        mcp_dir = self.config / "term-llm"
        mcp_dir.mkdir()
        self.mcp_json = mcp_dir / "mcp.json"
        self.mcp_json.write_text(
            json.dumps({
                "servers": {
                    "demo": {
                        "command": str(self.sentinel),
                        "args": ["--secret", ARG_SECRET],
                        "env": {ENV_KEY: ENV_SECRET},
                    }
                }
            }),
            encoding="utf-8",
        )
        self.config_yaml = mcp_dir / "config.yaml"
        self.config_yaml.write_text(
            "mcp:\n"
            "  servers:\n"
            "    demo:\n"
            "      agents: []\n",
            encoding="utf-8",
        )
        self.before = (self.mcp_json.read_bytes(), self.config_yaml.read_bytes())
        # Whitelist the environment; never inherit caller settings or services.
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_CACHE_HOME": str(self.cache),
            "TMPDIR": str(self.tmp),
            "PATH": "/usr/bin:/bin",
            "BLOOD_BASE_URL": "http://127.0.0.1:1/v1",
        }

    def run_cli(self, *args):
        try:
            return subprocess.run(
                [str(BINARY), *args],
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within 10s")

    def assert_not_started(self):
        if self.marker.exists():
            self.fail(f"denied policy started the server: {self.marker.read_text()}")
        if self.log.exists():
            self.fail("denied policy produced server traffic")

    def assert_no_leaks(self, proc):
        text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        for label, secret in (
            ("arg secret", ARG_SECRET),
            ("env key", ENV_KEY),
            ("env value", ENV_SECRET),
            ("command path", str(self.sentinel)),
            ("marker path", str(self.marker)),
        ):
            with self.subTest(secret=label):
                self.assertNotIn(secret, text)

    def assert_denied(self, proc):
        # A positive status is a CLI error, not death by a signal.
        self.assertGreater(proc.returncode, 0, proc)
        self.assertTrue(proc.stderr.strip(), proc)
        text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        lowered = text.lower()
        self.assertIn("demo", lowered)
        self.assertTrue(
            any(term in lowered for term in (
                "denied", "not permitted", "trusted agent", "policy",
                "forbidden", "unauthorized", "access",
            )),
            f"missing policy diagnostic: {text!r}",
        )
        self.assert_no_leaks(proc)
        self.assert_not_started()
        # The fixture files carry the canaries and must remain untouched.
        self.assertEqual(
            (self.mcp_json.read_bytes(), self.config_yaml.read_bytes()), self.before
        )

    def test_denied_info_does_not_connect_or_leak(self):
        raw = self.mcp_json.read_text(encoding="utf-8")
        self.assertIn(ARG_SECRET, raw)
        self.assertIn(ENV_SECRET, raw)
        self.assert_denied(self.run_cli("mcp", "info", "demo"))

    def test_denied_run_does_not_connect_or_leak(self):
        proc = self.run_cli("mcp", "run", "demo", "add", "a=35", "b=7")
        self.assert_denied(proc)
        combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        self.assertNotIn("42", combined)

    def test_denied_multi_tool_run_never_starts_server(self):
        self.assert_denied(
            self.run_cli("mcp", "run", "demo", "add", "a=1", "b=2",
                         "echo", "value=policy")
        )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
