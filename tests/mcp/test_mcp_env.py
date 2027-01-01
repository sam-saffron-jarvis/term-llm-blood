#!/usr/bin/env python3
"""Config env ${VAR} expansion and list redaction for MCP stdio servers.

Run: python3 -B tests/mcp/test_mcp_env.py ./term-llm [unittest args...]

The fake server is generated into an isolated temporary directory and records
only its own environment. No caller configuration or live service is used.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
TIMEOUT = 15
ARG_SECRET = "mcp-arg-secret-SHOULD-NOT-LEAK-51ab"
ENV_SECRET = "braced-env-secret-7f3c"
LITERAL_SECRET = "literal-env-secret-9d2e"

FAKE_SERVER = r'''#!/usr/bin/env python3
import json
import os
import pathlib
import sys

record = pathlib.Path(sys.argv[1])
marker = pathlib.Path(sys.argv[2])
marker.write_text("started", encoding="utf-8")
record.write_text(json.dumps(dict(os.environ)), encoding="utf-8")


def send(payload):
    print(json.dumps({"jsonrpc": "2.0", **payload}), flush=True)


for line in sys.stdin:
    if not line.strip():
        continue
    try:
        request = json.loads(line)
    except ValueError:
        continue
    if not isinstance(request, dict):
        continue
    method = request.get("method")
    params = request.get("params")
    if not isinstance(params, dict):
        params = {}
    response = None
    if method == "initialize":
        response = {
            "protocolVersion": params.get("protocolVersion", "2025-11-25"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "env-fixture", "version": "1.0"},
        }
    elif method == "ping":
        response = {}
    elif method == "tools/list":
        response = {"tools": [{
            "name": "echo",
            "description": "Echo a value.",
            "inputSchema": {
                "type": "object",
                "properties": {"value": {}},
                "required": ["value"],
            },
        }]}
    elif method == "tools/call":
        arguments = params.get("arguments")
        value = arguments.get("value", "") if isinstance(arguments, dict) else ""
        text = value if isinstance(value, str) else json.dumps(value)
        response = {"content": [{"type": "text", "text": text}], "isError": False}
    if "id" in request and response is not None:
        send({"id": request["id"], "result": response})
'''


class McpEnvTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-env-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("home", "xdg", "cache", "tmp", "cwd"):
            (self.root / name).mkdir()
        self.server = self.root / "fake_server.py"
        self.server.write_text(FAKE_SERVER, encoding="utf-8")
        self.record = self.root / "server_env.json"
        self.marker = self.root / "SERVER-STARTED"
        self.config = self.root / "xdg" / "term-llm" / "mcp.json"
        self.config.parent.mkdir(parents=True, exist_ok=True)
        # Whitelist the environment; never inherit caller settings or services.
        self.env = {
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.root / "xdg"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "TMPDIR": str(self.root / "tmp"),
            "PATH": "/usr/bin:/bin",
        }

    def write_config(self, env, args=None):
        server = {
            "command": sys.executable,
            "args": args if args is not None else [
                str(self.server), str(self.record), str(self.marker),
            ],
            "env": env,
        }
        self.config.write_text(
            json.dumps({"servers": {"demo": server}}), encoding="utf-8",
        )

    def run_cli(self, *args, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        try:
            return subprocess.run(
                [str(BINARY), "mcp", *args],
                cwd=self.root / "cwd",
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"mcp {args[0]!r} did not exit within {TIMEOUT}s")

    def recorded_env(self):
        self.assertTrue(self.marker.exists(), "fake MCP server never started")
        return json.loads(self.record.read_text(encoding="utf-8"))

    def test_config_env_expands_at_server_start(self):
        self.write_config(
            {
                "API_TOKEN": "${MCP_TEST_SECRET}",
                "COMBINED": "pre-${MCP_TEST_SECRET}-post",
                "LITERAL": "literal-value",
                "UNBRACED": "$MCP_TEST_SECRET",
            },
            args=[str(self.server), str(self.record), str(self.marker)],
        )
        proc = self.run_cli(
            "run", "demo", "echo", "value=expanded-ok",
            extra_env={"MCP_TEST_SECRET": ENV_SECRET},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertIn(b"expanded-ok", proc.stdout)
        self.assertNotIn(ENV_SECRET.encode(), proc.stdout + proc.stderr)

        env = self.recorded_env()
        self.assertEqual(env.get("API_TOKEN"), ENV_SECRET)
        self.assertEqual(env.get("COMBINED"), f"pre-{ENV_SECRET}-post")
        self.assertEqual(env.get("LITERAL"), "literal-value")
        # Only braced ${VAR} interpolation is MCP expansion, never shell-like $VAR.
        self.assertEqual(env.get("UNBRACED"), "$MCP_TEST_SECRET")
        self.assertIn("PATH", env)

    def test_missing_env_variable_fails_without_leaking(self):
        self.write_config({
            "API_TOKEN": "${MCP_MISSING_VAR}",
            "CANARY": LITERAL_SECRET,
        })
        proc = self.run_cli("run", "demo", "echo", "value=never")
        self.assertGreater(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, b"")
        self.assertTrue(proc.stderr.strip(), proc)
        combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        for label, value in (
            ("missing name", "MCP_MISSING_VAR"),
            ("canary value", LITERAL_SECRET),
            ("server path", str(self.server)),
            ("record path", str(self.record)),
        ):
            with self.subTest(leak=label):
                self.assertNotIn(value, combined)
        self.assertFalse(self.marker.exists(), "server started despite bad env")

    def test_deferred_env_values_rejected_without_shell_evaluation(self):
        shell_marker = self.root / "SHELL-RAN"
        cases = (
            ("deferred", "op://vault/item/field", ("op://", "vault")),
            ("command", f"$(touch {shell_marker})", (str(shell_marker),)),
        )
        for label, value, secrets in cases:
            with self.subTest(case=label):
                self.marker.unlink(missing_ok=True)
                self.record.unlink(missing_ok=True)
                self.write_config({"API_TOKEN": value})
                proc = self.run_cli("run", "demo", "echo", "value=never")
                self.assertGreater(proc.returncode, 0, proc)
                self.assertEqual(proc.stdout, b"")
                self.assertTrue(proc.stderr.strip(), proc)
                combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
                for secret in secrets:
                    self.assertNotIn(secret, combined)
                self.assertFalse(self.marker.exists(), "server started with deferred env")
                self.assertFalse(shell_marker.exists(), "$() env value was executed")

    def test_list_hides_env_values_keys_and_config_details(self):
        self.write_config(
            {
                "API_TOKEN": "${MCP_TEST_SECRET}",
                "OTHER_KEY": LITERAL_SECRET,
            },
            args=[
                str(self.server), str(self.record), str(self.marker),
                "--token", ARG_SECRET,
            ],
        )
        proc = self.run_cli("list", extra_env={"MCP_TEST_SECRET": ENV_SECRET})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        output = proc.stdout.decode("utf-8", "replace")
        self.assertIn("demo", output)
        combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        for label, secret in (
            ("expanded env value", ENV_SECRET),
            ("literal env value", LITERAL_SECRET),
            ("env key", "API_TOKEN"),
            ("other env key", "OTHER_KEY"),
            ("placeholder", "${MCP_TEST_SECRET}"),
            ("arg secret", ARG_SECRET),
            ("server path", str(self.server)),
            ("record path", str(self.record)),
            ("marker path", str(self.marker)),
        ):
            with self.subTest(leak=label):
                self.assertNotIn(secret, combined)

        # Positive control: the secrets genuinely are in config and process env.
        raw = self.config.read_text(encoding="utf-8")
        self.assertIn("${MCP_TEST_SECRET}", raw)
        self.assertIn(LITERAL_SECRET, raw)
        self.assertFalse(self.marker.exists(), "mcp list started a server")
        self.assertFalse(self.record.exists(), "mcp list connected to a server")

    def test_list_does_not_expand_or_require_server_env(self):
        self.write_config({"API_TOKEN": "${MCP_UNSET_LIST_VAR}"})
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        output = proc.stdout.decode("utf-8", "replace")
        self.assertIn("demo", output)
        self.assertNotIn("MCP_UNSET_LIST_VAR", output)
        self.assertNotIn("${", output)
        self.assertFalse(self.marker.exists(), "mcp list started a server")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
