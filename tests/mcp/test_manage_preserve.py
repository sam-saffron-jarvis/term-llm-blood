#!/usr/bin/env python3
"""Offline MCP catalog preservation checks: python3 -B tests/mcp/test_manage_preserve.py ./term-llm."""

from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY: Path | None = None
FIXTURE_TOKEN = "synthetic-a45-preservation-token"


class McpPreservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="term-llm-a45-preserve-")
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.home = self.cwd / "home"
        self.home.mkdir(mode=0o700)
        self.xdg = self.cwd / "xdg"
        self.xdg.mkdir(mode=0o700)
        self.catalog = self.xdg / "term-llm" / "mcp.json"
        self.catalog.parent.mkdir(mode=0o700)
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "XDG_CACHE_HOME": str(self.cwd / "cache"),
            "XDG_DATA_HOME": str(self.cwd / "data"),
            "XDG_STATE_HOME": str(self.cwd / "state"),
            "TMPDIR": str(self.cwd),
            "PATH": "/usr/bin:/bin",
        }
        self.marker = self.cwd / "server-started"
        self.script = self.cwd / "sentinel.py"
        self.script.write_text(
            "from pathlib import Path\n"
            f"Path({str(self.marker)!r}).touch()\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: self.assertFalse(self.marker.exists(), "MCP server was started"))

    def seed(self, text):
        self.catalog.write_text(text, encoding="utf-8")
        self.catalog.chmod(0o600)
        return self.catalog.read_bytes()

    def document(self):
        return json.loads(self.catalog.read_bytes(), parse_float=Decimal)

    def run_mcp(self, *args, success=True):
        proc = subprocess.run(
            [str(BINARY), "mcp", *args],
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        self.assertNotIn(FIXTURE_TOKEN.encode(), proc.stdout + proc.stderr)
        if success:
            self.assertEqual(proc.returncode, 0, proc.stderr)
        else:
            self.assertNotEqual(proc.returncode, 0, proc)
            self.assertEqual(proc.stdout, b"")

    def test_edits_preserve_unrelated_entries_and_match_exact_names(self):
        stdio = json.dumps({
            "command": sys.executable,
            "args": [str(self.script)],
            "env": {"EXAMPLE_TOKEN": FIXTURE_TOKEN},
            "always_load": ["lookup"],
            "sampling": {"enabled": False, "max_tokens": 256},
        })
        # The escaped name still denotes "alpha". Nested braces, arrays and
        # high-precision numbers catch lossy JSON or string-based rewrites.
        before = self.seed(r'''{
  "unknown_before": {"counter": 9007199254740993, "items": [null, true, {"x": []}]},
  "servers": {
    "remote": {
      "type": "http",
      "url": "http://127.0.0.1:9/mcp",
      "headers": {"Authorization": "Bearer TOKEN_PLACEHOLDER"},
      "oauth": {"disabled": true, "scopes": ["read"]},
      "linked_devices": true,
      "vendor_extension": {"precision": 0.12345678901234567890123,
                           "nested": [{"text": "}, [\"servers\"]", "unicode": "\u96ea"}, false]}
    },
    "\u0061lpha": STDIO_PLACEHOLDER
  },
  "unknown_after": ["trailing field", {"servers": {"alpha": "not a server"}}]
}
'''.replace("TOKEN_PLACEHOLDER", FIXTURE_TOKEN).replace("STDIO_PLACEHOLDER", stdio))
        expected = self.document()
        entry = {"command": sys.executable, "args": [str(self.script)]}
        command = ("--", entry["command"], *entry["args"])

        self.run_mcp("add", "alpha", *command, success=False)
        self.assertEqual(self.catalog.read_bytes(), before)

        for name in ("alpha-extra", "Alpha"):
            with self.subTest(add=name):
                self.run_mcp("add", name, *command)
                expected["servers"][name] = entry
                self.assertEqual(self.document(), expected)

        after_add = self.catalog.read_bytes()
        for name in ("alph", "ALPHA", "alpha-ex", "missing"):
            with self.subTest(absent=name):
                self.run_mcp("remove", name, success=False)
                self.assertEqual(self.catalog.read_bytes(), after_add)

        for name in ("alpha", "alpha-extra", "Alpha"):
            with self.subTest(remove=name):
                self.run_mcp("remove", name)
                del expected["servers"][name]
                self.assertEqual(self.document(), expected)

    def test_final_removal_leaves_empty_catalog_that_can_be_reused(self):
        self.seed('{"annotation":{"version":4},"servers":{"last":{"command":"/unused"}}}\n')
        self.run_mcp("remove", "last")
        self.assertEqual(self.document(), {"annotation": {"version": 4}, "servers": {}})

        self.run_mcp("add", "last", "--", sys.executable, str(self.script))
        self.assertEqual(self.document(), {
            "annotation": {"version": 4},
            "servers": {"last": {"command": sys.executable, "args": [str(self.script)]}},
        })


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
