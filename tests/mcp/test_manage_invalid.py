#!/usr/bin/env python3
"""MCP management rejects unsafe input without replacing or exposing the catalog.

Run with: python3 -B tests/mcp/test_manage_invalid.py ./term-llm
"""

import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import unittest


BINARY = None
CATALOG_LIMIT = 1024 * 1024
CONFIG_MARKER = b"A45_SYNTHETIC_CONFIG_91ac"
ARG_MARKER = "A45_SYNTHETIC_ARG_35ef"
VALID_CATALOG = (
    b'{"servers":{"existing":{"command":"' + CONFIG_MARKER + b'"}}}\n'
)


class McpInvalidManagementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-a45-invalid-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "home"
        home.mkdir()
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }
        self.catalog = self.root / "config" / "term-llm" / "mcp.json"
        self.catalog.parent.mkdir(parents=True)

    def cli(self, *args, env=None):
        return subprocess.run(
            [str(BINARY), "mcp", *args],
            cwd=self.root,
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )

    def assert_rejected(self, original, *args, env=None):
        before = self.catalog.stat()
        result = self.cli(*args, env=env)
        self.assertEqual(self.catalog.read_bytes(), original, "catalog bytes changed")
        after = self.catalog.stat()
        self.assertEqual(
            (after.st_dev, after.st_ino),
            (before.st_dev, before.st_ino),
            "catalog was replaced",
        )
        self.assertNotEqual(result.returncode, 0, "unexpected success")
        self.assertEqual(result.stdout, b"", "rejected command wrote to stdout")
        self.assertTrue(result.stderr.strip(), "missing diagnostic")
        for marker in (CONFIG_MARKER, ARG_MARKER.encode()):
            self.assertNotIn(marker, result.stderr, "diagnostic leaked a synthetic value")

    def assert_bad_catalog(self, original):
        self.catalog.write_bytes(original)
        for args in (
            ("add", "new", "--", ARG_MARKER),
            ("status",),
            ("status", "existing"),
            ("remove", "existing"),
        ):
            with self.subTest(args=args):
                self.assert_rejected(original, *args)

    def test_invalid_catalogs_are_not_used(self):
        cases = {
            "truncated": VALID_CATALOG.rstrip()[:-1],
            "trailing garbage": VALID_CATALOG + b"trailing",
            "duplicate server name": (
                b'{"servers":{"existing":{"command":"' + CONFIG_MARKER
                + b'"},"existing":{"command":"other"}}}'
            ),
            "duplicate decoded property outside servers": (
                b'{"servers":{},"opaque":"' + CONFIG_MARKER
                + b'","\\u006fpaque":false}'
            ),
            "servers is not an object": b'{"servers":["' + CONFIG_MARKER + b'"]}',
            "ambiguous Go alias": b'{"servers":{},"Servers":{"existing":{"command":"fixture"}}}',
            "invalid UTF-8": b'{"servers":{},"opaque":"\xff"}',
        }
        for case, original in cases.items():
            with self.subTest(case=case):
                self.assert_bad_catalog(original)

    def test_config_size_limit(self):
        # Both inputs are valid JSON; only their trailing whitespace differs.
        under_limit = VALID_CATALOG.ljust(CATALOG_LIMIT - 1, b" ")
        self.catalog.write_bytes(under_limit)
        result = self.cli("status", "existing")
        self.assertEqual(result.returncode, 0, "valid under-limit catalog rejected")
        self.assertIn(b"transport: stdio", result.stdout)
        self.assertNotIn(CONFIG_MARKER, result.stdout + result.stderr)

        exact_limit = VALID_CATALOG.ljust(CATALOG_LIMIT, b" ")
        self.catalog.write_bytes(exact_limit)
        result = self.cli("status", "existing")
        self.assertEqual(result.returncode, 0, "valid exact-limit catalog rejected")
        self.assertIn(b"transport: stdio", result.stdout)
        self.assertNotIn(CONFIG_MARKER, result.stdout + result.stderr)
        # Editing would overflow the cap even though the original is valid.
        self.assert_rejected(exact_limit, "add", "new", "--", ARG_MARKER)

        over_limit = exact_limit + b" "
        self.assertEqual(len(over_limit), CATALOG_LIMIT + 1)
        self.assertEqual(json.loads(over_limit), json.loads(VALID_CATALOG))
        self.assert_bad_catalog(over_limit)

    def test_invalid_adds_never_connect(self):
        self.catalog.write_bytes(VALID_CATALOG)
        # A local trap catches proxy-aware registry fallback and direct requests
        # to the malformed loopback URL. Nothing is served and no real endpoint
        # is supplied. The child must reject all inputs without even connecting.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            proxy = f"http://127.0.0.1:{port}"
            env = dict(self.env, NO_PROXY="", no_proxy="")
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[key] = env[key.lower()] = proxy

            cases = (
                ("invalid name", (f".{ARG_MARKER}", "--", "fixture")),
                ("missing executable", ("new", "--")),
                ("blank executable", ("new", "--", "  ")),
                ("malformed URL", (f"{proxy}/%zz{ARG_MARKER}",)),
                ("registry package", (f"@{ARG_MARKER}/mcp",)),
                ("registry search term", (ARG_MARKER,)),
            )
            for case, args in cases:
                with self.subTest(case=case):
                    self.assert_rejected(VALID_CATALOG, "add", *args, env=env)
                    self.assertFalse(
                        select.select([listener], [], [], 0)[0],
                        "rejected add attempted a network connection",
                    )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()
