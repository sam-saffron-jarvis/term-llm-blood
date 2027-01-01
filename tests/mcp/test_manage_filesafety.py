#!/usr/bin/env python3
"""MCP catalog publication and unsafe-path boundaries for the Blood CLI.

Run with: python3 -B tests/mcp/test_manage_filesafety.py /path/to/term-llm
"""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


BINARY = None
CANARY = b"A45_SYNTHETIC_PRIVATE_CATALOG_VALUE"
SEED = b'{"servers":{"saved":{"command":"' + CANARY + b'"}}}\n'


class McpFileSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-mcp-filesafety-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "home"
        xdg = self.root / "xdg"
        self.directory = xdg / "term-llm"
        home.mkdir()
        self.directory.mkdir(parents=True)
        self.catalog = self.directory / "mcp.json"
        self.lock = self.directory / "mcp.json.lock"
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }
        self.add = ("add", "fresh", "--", str(self.root / "not-an-executable"))
        self.remove = ("remove", "saved")

    def cli(self, *args):
        try:
            result = subprocess.run(
                [str(BINARY), "mcp", *args],
                cwd=self.root,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=8,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"mcp {args[0]} did not exit within 8s")
        self.assertNotIn(CANARY, result.stdout + result.stderr)
        return result

    def assert_rejected(self, *args):
        result = self.cli(*args)
        self.assertNotEqual(result.returncode, 0, args)
        self.assertEqual(result.stdout, b"", args)
        self.assertTrue(result.stderr.strip(), args)

    def assert_private_publication(self, names):
        st = self.catalog.lstat()
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        self.assertEqual(set(json.loads(self.catalog.read_bytes())["servers"]), names)
        self.assert_names("mcp.json", "mcp.json.lock")
        self.assertTrue(stat.S_ISREG(self.lock.lstat().st_mode))

    def assert_names(self, *names):
        self.assertEqual({p.name for p in self.directory.iterdir()}, set(names))

    def assert_same_identity(self, actual, expected):
        self.assertEqual(
            (actual.st_dev, actual.st_ino, actual.st_mode),
            (expected.st_dev, expected.st_ino, expected.st_mode),
        )

    def assert_no_publication(self):
        # Edit attempts may persist the cooperative lock even on rejection.
        names = ["mcp.json"]
        if self.lock.exists():
            self.assertTrue(stat.S_ISREG(self.lock.lstat().st_mode))
            names.append(self.lock.name)
        self.assert_names(*names)

    def test_create_and_replace_catalog_publish_private_regular_files(self):
        result = self.cli(*self.add)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_private_publication({"fresh"})

        # Seed a permissive old mode explicitly, without changing process umask.
        self.catalog.chmod(0o644)
        result = self.cli("remove", "fresh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_private_publication(set())

    def test_catalog_symlink_never_followed_or_replaced(self):
        target = self.root / "private-target"
        target.write_bytes(SEED)
        original = target.stat()
        self.catalog.symlink_to(target)
        self.assert_rejected("status", "saved")
        self.assert_names("mcp.json")  # Status must not create a lock.
        for args in (self.add, self.remove):
            with self.subTest(operation=args[0]):
                self.assert_rejected(*args)
                self.assertEqual(self.catalog.readlink(), target)
                self.assert_same_identity(target.stat(), original)
                self.assertEqual(target.read_bytes(), SEED)
                self.assert_no_publication()

    def test_lock_symlink_never_followed_or_replaced(self):
        self.catalog.write_bytes(SEED)
        original = self.catalog.stat()
        target = self.root / "lock-target"
        target.write_bytes(CANARY)
        target_stat = target.stat()
        self.lock.symlink_to(target)
        for args in (self.add, self.remove):
            with self.subTest(operation=args[0]):
                self.assert_rejected(*args)
                self.assertEqual(self.lock.readlink(), target)
                self.assert_same_identity(target.stat(), target_stat)
                self.assertEqual(target.read_bytes(), CANARY)
                self.assert_same_identity(self.catalog.stat(), original)
                self.assertEqual(self.catalog.read_bytes(), SEED)
                self.assert_names("mcp.json", "mcp.json.lock")

    def assert_nonregular_rejected(self, check=None):
        original = self.catalog.lstat()
        self.assert_rejected("status")
        self.assert_names("mcp.json")
        for args in (self.add, self.remove):
            with self.subTest(operation=args[0]):
                self.assert_rejected(*args)
                self.assert_same_identity(self.catalog.lstat(), original)
                if check is not None:
                    check()
                self.assert_no_publication()

    def test_catalog_directory_is_not_replaced(self):
        self.catalog.mkdir()
        child = self.catalog / "sentinel"
        child.write_bytes(CANARY)

        def check():
            self.assertEqual(list(self.catalog.iterdir()), [child])
            self.assertEqual(child.read_bytes(), CANARY)

        self.assert_nonregular_rejected(check)

    def test_catalog_fifo_is_rejected_without_blocking(self):
        os.mkfifo(self.catalog, 0o600)
        self.assert_nonregular_rejected()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /path/to/term-llm")
    BINARY = Path(sys.argv.pop()).resolve(strict=True)
    unittest.main()
