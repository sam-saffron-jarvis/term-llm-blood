#!/usr/bin/env python3
"""Bad MCP configs must fail closed and never echo configuration details.

Run with: python3 -B tests/mcp/test_mcp_badconfig.py ./term-llm
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
TIMEOUT = 8

CANARIES = (
    b"CMD_CANARY_7f3a",
    b"ARG_CANARY_7f3a",
    b"ENV_CANARY_7f3a",
    b"URL_CANARY_7f3a",
    b"HEADER_CANARY_7f3a",
    b"RAW_CANARY_7f3a",
)

# Deliberately malformed documents carrying canaries in every sensitive field.
BAD_JSON_CASES = {
    "truncated": (
        '{"servers":{"demo":{"command":"CMD_CANARY_7f3a",'
        '"args":["ARG_CANARY_7f3a"],'
        '"env":{"API_TOKEN":"ENV_CANARY_7f3a"},'
        '"url":"https://URL_CANARY_7f3a.invalid/mcp",'
        '"headers":{"Authorization":"Bearer HEADER_CANARY_7f3a"}},'
        '"raw":"RAW_CANARY_7f3a"}'
    ),
    "trailing garbage": (
        '{"servers":{"demo":{"command":"CMD_CANARY_7f3a",'
        '"args":["ARG_CANARY_7f3a"],'
        '"env":{"API_TOKEN":"ENV_CANARY_7f3a"},'
        '"url":"https://URL_CANARY_7f3a.invalid/mcp",'
        '"headers":{"Authorization":"Bearer HEADER_CANARY_7f3a"}},'
        '"raw":"RAW_CANARY_7f3a"}} trailing'
    ),
    "not an object": '["RAW_CANARY_7f3a", "ARG_CANARY_7f3a"',
}


class McpBadConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-mcp-badconfig-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.cwd = self.root / "cwd"
        for path in (self.home, self.xdg, self.cwd):
            path.mkdir()
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }

    def xdg_mcp_path(self):
        return self.xdg / "term-llm" / "mcp.json"

    def home_mcp_path(self):
        return self.home / ".config" / "term-llm" / "mcp.json"

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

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

    def assert_no_leak(self, result, context=""):
        output = result.stdout + result.stderr
        for canary in CANARIES:
            self.assertNotIn(
                canary,
                output,
                f"{context}: leaked {canary!r} in output: {output!r}",
            )
        for header in (b"Bearer", b"Authorization"):
            self.assertNotIn(
                header,
                output,
                f"{context}: leaked header material in output: {output!r}",
            )

    def assert_clean_failure(self, result, context=""):
        self.assertNotEqual(
            result.returncode, 0,
            f"{context}: expected failure, stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertEqual(
            result.stdout, b"",
            f"{context}: errors must go to stderr, stdout={result.stdout!r}",
        )
        self.assertTrue(
            result.stderr.strip(),
            f"{context}: missing diagnostic on stderr",
        )
        self.assert_no_leak(result, context)

    def test_invalid_global_json_fails_without_leaking(self):
        xdg_env = dict(self.env)
        home_env = dict(self.env)
        home_env.pop("XDG_CONFIG_HOME")
        locations = (
            ("xdg", self.xdg_mcp_path, xdg_env),
            ("home", self.home_mcp_path, home_env),
        )
        commands = (
            ("mcp", "list"),
            ("mcp", "info", "demo"),
            ("mcp", "run", "demo", "echo"),
        )
        for label, text in BAD_JSON_CASES.items():
            for location, path_fn, env in locations:
                for old_path in (self.xdg_mcp_path(), self.home_mcp_path()):
                    if old_path.exists():
                        old_path.unlink()
                self.write(path_fn(), text)
                for args in commands:
                    context = f"{label} in {location}: {args!r}"
                    with self.subTest(case=label, location=location, args=args):
                        self.assert_clean_failure(self.cli(*args, env=env), context)

    def test_absent_server_with_valid_config_does_not_start_or_leak(self):
        marker = self.root / "server-started"
        config = {
            "servers": {
                "demo": {
                    "command": "python3",
                    "args": [
                        "-c",
                        f"open({str(marker)!r}, 'w').write('x')",
                        "ARG_CANARY_7f3a",
                    ],
                    "env": {"API_TOKEN": "ENV_CANARY_7f3a"},
                },
                "remote": {
                    "type": "http",
                    "url": "https://URL_CANARY_7f3a.invalid/mcp",
                    "headers": {
                        "Authorization": "Bearer HEADER_CANARY_7f3a",
                    },
                },
            },
        }
        self.write(self.xdg_mcp_path(), json.dumps(config))

        # Listing configured names is allowed, but it must not stop or leak.
        listed = self.cli("mcp", "list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stderr, b"")
        self.assertIn(b"demo", listed.stdout)
        self.assertIn(b"remote", listed.stdout)
        self.assert_no_leak(listed, "mcp list")
        self.assertFalse(marker.exists(), "mcp list started a configured server")

        commands = (
            ("mcp", "info", "ghost"),
            ("mcp", "run", "ghost", "echo"),
            ("mcp", "run", "ghost", "echo", '{"value":"x"}'),
        )
        for args in commands:
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assert_clean_failure(result, repr(args))
                self.assertFalse(
                    marker.exists(),
                    f"{args!r} started an unrelated configured server",
                )

    def test_absent_server_without_any_config_fails_cleanly(self):
        env = dict(self.env)
        env.pop("XDG_CONFIG_HOME")
        for args in (
            ("mcp", "info", "ghost"),
            ("mcp", "run", "ghost", "echo"),
        ):
            with self.subTest(args=args):
                self.assert_clean_failure(self.cli(*args, env=env), repr(args))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
