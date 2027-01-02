#!/usr/bin/env python3
"""Offline mcp info checks: python3 -B tests/mcp/test_mcp_info.py ./term-llm [-v].

Runs `mcp info demo` against the local stdio fixture and verifies the tool
paginating list is traversed after initialize, in server page order.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


BINARY = None
TIMEOUT = 15
FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
SECRET = "synthetic-mcp-info-secret"


class McpInfoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-info-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.log = self.root / "requests.jsonl"
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }

    def write_config(self):
        config = self.xdg / "term-llm" / "mcp.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            json.dumps(
                {
                    "servers": {
                        "demo": {
                            "command": "python3",
                            "args": [str(FIXTURE.resolve()), str(self.log)],
                            "env": {"DEMO_TOKEN": SECRET},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

    def test_info_paginates_tools_after_initialize(self):
        self.assertTrue(FIXTURE.is_file(), f"missing fixture: {FIXTURE}")
        self.write_config()
        try:
            proc = subprocess.run(
                [str(BINARY), "mcp", "info", "demo"],
                cwd=self.root,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"mcp info did not exit within {TIMEOUT}s")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")

        self.assertTrue(self.log.is_file(), "fixture recorded no requests")
        records = [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        methods = [record.get("method") for record in records]

        self.assertEqual(methods[0], "initialize", methods)
        self.assertIn("id", records[0], records[0])
        initialize = [i for i, method in enumerate(methods) if method == "initialize"]
        self.assertEqual(len(initialize), 1, methods)
        notifications = [
            i for i, method in enumerate(methods) if method == "notifications/initialized"
        ]
        self.assertEqual(len(notifications), 1, methods)
        self.assertNotIn("id", records[notifications[0]], records[notifications[0]])
        lists = [i for i, method in enumerate(methods) if method == "tools/list"]
        self.assertEqual(len(lists), 2, methods)
        self.assertEqual(initialize[0], 0, methods)
        self.assertLess(initialize[0], notifications[0])
        self.assertLess(notifications[0], lists[0])
        self.assertLess(lists[0], lists[1])

        first_params = records[lists[0]].get("params") or {}
        second_params = records[lists[1]].get("params") or {}
        self.assertFalse(first_params.get("cursor"), first_params)
        cursor = second_params.get("cursor")
        self.assertIsInstance(cursor, str, second_params)
        self.assertTrue(cursor, second_params)

        # Shell completion for "mcp run" reads the saved tool list.
        saved = json.loads(next(self.root.rglob("mcp-tools-cache.json")).read_text(encoding="utf-8"))
        self.assertEqual([tool.keys() for tool in saved["servers"]["demo"]],
                         [{"Name", "Description", "Schema"}] * 3)

        stdout = proc.stdout.decode("utf-8")
        self.assertIn("MCP server 'demo'", stdout)
        self.assertIn("Available tools (3)", stdout)
        positions = []
        for name in ("add", "echo", "fail"):
            match = re.search(rf"^\s*-\s*{re.escape(name)}\b", stdout, re.MULTILINE)
            self.assertIsNotNone(match, (name, stdout))
            positions.append(match.start())
        self.assertEqual(positions, sorted(positions), stdout)
        self.assertNotIn(SECRET, stdout)
        self.assertNotIn(SECRET, proc.stderr.decode("utf-8"))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
