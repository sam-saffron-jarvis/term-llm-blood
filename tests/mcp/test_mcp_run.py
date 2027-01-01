#!/usr/bin/env python3
"""Hermetic MCP direct-run tests: python3 -B tests/mcp/test_mcp_run.py ./term-llm."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'


class McpRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-mcp-run-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.mcp_config = self.xdg / "term-llm/mcp.json"
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }

    def configure(self, log_path):
        config = {
            "servers": {
                "demo": {
                    "command": "python3",
                    "args": [str(FIXTURE), str(log_path)],
                }
            }
        }
        self.mcp_config.parent.mkdir(parents=True, exist_ok=True)
        self.mcp_config.write_text(json.dumps(config), encoding="utf-8")

    def cli(self, *args):
        return subprocess.run(
            [str(BINARY), *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            timeout=15,
        )

    def wire(self, log_path):
        lines = log_path.read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines if line.strip()]
        for record in records:
            self.assertIsInstance(record, dict, records)
        return records

    def assert_add(self, name, extra_args, expected_text, expected_args,
                   expected_types):
        log_path = self.root / f"{name}.jsonl"
        self.configure(log_path)
        result = self.cli("mcp", "run", "demo", "add", *extra_args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected_text + "\n")
        self.assertEqual(result.stderr, "")

        records = self.wire(log_path)
        methods = [record.get("method") for record in records]
        self.assertIn("initialize", methods, records)
        self.assertIn("tools/list", methods, records)
        calls = [record for record in records
                 if record.get("method") == "tools/call"]
        self.assertEqual(len(calls), 1, records)
        params = calls[0]["params"]
        self.assertEqual(params["name"], "add", params)
        arguments = params["arguments"]
        self.assertEqual(arguments, expected_args, arguments)
        for key, expected_type in expected_types.items():
            self.assertIs(type(arguments[key]), expected_type, arguments)

    def test_add_key_value_integer_arguments(self):
        self.assert_add(
            "ints", ("a=35", "b=7"), "42", {"a": 35, "b": 7},
            {"a": int, "b": int},
        )

    def test_add_key_value_float_arguments(self):
        self.assert_add(
            "float", ("a=1.5", "b=2"), "3.5", {"a": 1.5, "b": 2},
            {"a": float, "b": int},
        )

    def test_add_json_typed_number_arguments(self):
        self.assert_add(
            "json", ('{"a": 19, "b": 2.5}',), "21.5", {"a": 19, "b": 2.5},
            {"a": int, "b": float},
        )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
