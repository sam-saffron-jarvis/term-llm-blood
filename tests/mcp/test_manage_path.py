#!/usr/bin/env python3
"""Offline MCP catalog routing: python3 -B tests/mcp/test_manage_path.py ./term-llm."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None


class McpCatalogPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="term-llm-path-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg-config"
        self.home.mkdir()
        self.xdg.mkdir()
        self.home_catalog = self.home / ".config" / "term-llm" / "mcp.json"
        self.xdg_catalog = self.xdg / "term-llm" / "mcp.json"
        self.command = str(self.root / "nonexistent-server")
        # Do not inherit credentials, service settings, or account paths.
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "TMPDIR": str(self.root),
            "PATH": os.defpath,
            "LC_ALL": "C",
        }

    def run_mcp(self, *args, env=None, prefix=()):
        return subprocess.run(
            [str(BINARY), *prefix, "mcp", *args],
            cwd=self.root,
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_servers(self, path, expected):
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config["servers"], expected)

    def seed_catalog(self, path, name):
        data = (json.dumps({"servers": {name: {"command": self.command}}}) + "\n").encode()
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        return data

    def test_absolute_xdg_wins_for_add_and_remove(self):
        original_home = self.seed_catalog(self.home_catalog, "shared")
        # The same name in HOME must neither block the add nor be removed.
        self.assert_success(self.run_mcp("add", "shared", "--", self.command))
        self.assert_servers(self.xdg_catalog, {"shared": {"command": self.command}})
        self.assertEqual(self.home_catalog.read_bytes(), original_home)
        self.assert_success(self.run_mcp("remove", "shared"))
        self.assert_servers(self.xdg_catalog, {})
        self.assertEqual(self.home_catalog.read_bytes(), original_home)
        self.assertFalse(self.home_catalog.with_name("mcp.json.lock").exists())

    def check_home_fallback(self, xdg_value):
        original_xdg = self.seed_catalog(self.xdg_catalog, "fallback")
        env = self.env.copy()
        if xdg_value is None:
            del env["XDG_CONFIG_HOME"]
        else:
            env["XDG_CONFIG_HOME"] = xdg_value
        self.assert_success(self.run_mcp("add", "fallback", "--", self.command, env=env))
        self.assert_servers(self.home_catalog, {"fallback": {"command": self.command}})
        self.assert_success(self.run_mcp("remove", "fallback", env=env))
        self.assert_servers(self.home_catalog, {})
        self.assertEqual(self.xdg_catalog.read_bytes(), original_xdg)
        self.assertFalse(self.xdg_catalog.with_name("mcp.json.lock").exists())
        self.assertFalse((self.root / "term-llm").exists())

    def test_home_fallback_when_xdg_is_unset(self):
        self.check_home_fallback(None)

    def test_home_fallback_when_xdg_is_empty(self):
        self.check_home_fallback("")

    def test_yaml_override_does_not_retarget_catalog(self):
        yaml_path = self.root / "override" / "config.yaml"
        sibling_catalog = yaml_path.with_name("mcp.json")
        original_sibling = self.seed_catalog(sibling_catalog, "decoy")
        original_yaml = b"{}\n"
        yaml_path.write_bytes(original_yaml)
        prefix = ("--config", str(yaml_path))
        self.assert_success(self.run_mcp("add", "selected", "--", self.command, prefix=prefix))
        self.assert_servers(self.xdg_catalog, {"selected": {"command": self.command}})
        status = self.run_mcp("status", prefix=prefix)
        self.assert_success(status)
        self.assertIn(b"selected", status.stdout.splitlines())
        self.assertNotIn(b"decoy", status.stdout.splitlines())
        self.assert_success(self.run_mcp("remove", "selected", prefix=prefix))
        self.assert_servers(self.xdg_catalog, {})
        self.assertEqual(sibling_catalog.read_bytes(), original_sibling)
        self.assertEqual(yaml_path.read_bytes(), original_yaml)
        self.assertFalse(sibling_catalog.with_name("mcp.json.lock").exists())
        self.assertFalse(self.home_catalog.parent.exists())

    def test_management_help_and_no_session_are_isolated(self):
        before = set(self.root.rglob("*"))
        help_result = self.run_mcp("add", "--help=true", prefix=("--no-session=false",))
        self.assert_success(help_result)
        self.assertIn(b"mcp add <name-or-url> | add <name> -- <command>", help_result.stdout)
        empty = self.run_mcp("status", "--help=false", "--no-session", prefix=("--no-session",))
        self.assert_success(empty)
        self.assertEqual(empty.stdout, b"")
        for prefix in (("--no-session=invalid",), ()):
            bad = self.run_mcp("add", "demo", "--no-session=invalid", "--", self.command, prefix=prefix)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, b"")
            self.assertIn(b"strconv.ParseBool", bad.stderr)
        self.assertEqual(set(self.root.rglob("*")), before)
        self.assert_success(self.run_mcp("add", "demo", "--", self.command, prefix=("--no-session",)))
        self.assert_servers(self.xdg_catalog, {"demo": {"command": self.command}})

    def check_missing_status(self, env=None):
        before = set(self.root.rglob("*"))
        result = self.run_mcp("status", env=env)
        self.assert_success(result)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(set(self.root.rglob("*")), before)
        missing = self.run_mcp("status", "missing", env=env)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b"")
        self.assertEqual(set(self.root.rglob("*")), before)

    def test_missing_status_does_not_create_catalog_lock_or_directory(self):
        self.check_missing_status()
        env = self.env.copy()
        del env["XDG_CONFIG_HOME"]
        self.check_missing_status(env)
        # Even if the parent is present, status must not create a lock.
        self.xdg_catalog.parent.mkdir()
        self.check_missing_status()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /path/to/term-llm")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
