#!/usr/bin/env python3
"""Direct `mcp run` failure: isError exits nonzero, once, without retry.

Run: python3 -B tests/mcp/test_mcp_error.py ./term-llm [unittest args...]
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parents[1] / "support"
FIXTURE = HERE / "mcp_fixture.py"
SECRET = "BLOOD-MCP-ERROR-ENV-CANARY-4f19"

BINARY = None


def read_log(path):
    """Return (tools/call names, initialize count) from the fixture JSONL log."""
    calls = []
    inits = 0
    if not path.exists():
        return calls, inits
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        request = record.get("request")
        if not isinstance(request, dict):
            request = record
        method = request.get("method")
        params = request.get("params")
        if method == "tools/call":
            calls.append(params.get("name") if isinstance(params, dict) else None)
        elif method == "initialize":
            inits += 1
    return calls, inits


class McpDirectError(unittest.TestCase):
    def setUp(self):
        self.assertTrue(FIXTURE.is_file(), f"missing MCP test helper: {FIXTURE}")
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-error-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("home", "config", "cache", "tmp", "cwd"):
            (self.root / name).mkdir()
        self.log = self.root / "inbound.jsonl"
        config_dir = self.root / "config" / "term-llm"
        config_dir.mkdir()
        # Global Go-format mcp.json; env canary must never appear in diagnostics.
        (config_dir / "mcp.json").write_text(
            json.dumps({
                "servers": {
                    "demo": {
                        "command": sys.executable,
                        "args": [str(FIXTURE), str(self.log)],
                        "env": {"DEMO_SECRET": SECRET},
                    }
                }
            }),
            encoding="utf-8",
        )

    def run_mcp(self, *args):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(
            [str(BINARY), "mcp", "run", *args],
            cwd=self.root / "cwd",
            env={
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "XDG_CACHE_HOME": str(self.root / "cache"),
                "TMPDIR": str(self.root / "tmp"),
                "PATH": "/usr/bin:/bin",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
        )
        combined = (result.stdout + result.stderr).decode("utf-8", "replace")
        return result, combined

    def assert_no_leaks(self, combined):
        self.assertNotIn(SECRET, combined)
        self.assertNotIn(str(FIXTURE), combined)
        self.assertNotIn(str(self.log), combined)

    def test_is_error_exits_nonzero_once_without_retry(self):
        result, combined = self.run_mcp("demo", "fail")
        # A positive status is a CLI error, not death by signal.
        self.assertGreater(result.returncode, 0, result)
        self.assertTrue(result.stderr.strip(), result)
        self.assert_no_leaks(combined)
        calls, inits = read_log(self.log)
        self.assertEqual(calls, ["fail"], "failed tool must be called exactly once, no retry")
        self.assertLessEqual(inits, 1, "server must not be restarted for a retry")

    def test_error_stops_multi_tool_without_retry(self):
        result, combined = self.run_mcp("demo", "fail", "add", "a=1", "b=2")
        self.assertGreater(result.returncode, 0, result)
        self.assertTrue(result.stderr.strip(), result)
        self.assert_no_leaks(combined)
        calls, inits = read_log(self.log)
        # The error stops the run: no retry of fail and no later tool call.
        self.assertEqual(calls, ["fail"], result)
        self.assertLessEqual(inits, 1)

    def test_success_control_add(self):
        result, combined = self.run_mcp("demo", "add", "a=1", "b=2")
        self.assertEqual(result.returncode, 0, result)
        self.assertIn("3", result.stdout.decode("utf-8", "replace"), result)
        self.assert_no_leaks(combined)
        calls, inits = read_log(self.log)
        self.assertEqual(calls, ["add"], result)
        self.assertEqual(inits, 1, "control run must start the fixture once")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
