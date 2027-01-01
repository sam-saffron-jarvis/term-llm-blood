#!/usr/bin/env python3
"""Offline config path selection: python3 -B tests/config/test_scalar_path.py /path/to/term-llm."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None


class ConfigPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="term-llm-a51-path-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "home"
        xdg = self.root / "xdg"
        home.mkdir(mode=0o700)
        xdg.mkdir(mode=0o700)
        self.home_yaml = home / ".config" / "term-llm" / "config.yaml"
        self.xdg_yaml = xdg / "term-llm" / "config.yaml"
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "TMPDIR": str(self.root),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

    def run_config(self, *args, flags=()):
        return subprocess.run(
            [str(BINARY), *flags, "config", *args],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )

    def config(self, *args, flags=(), expected):
        result = self.run_config(*args, flags=flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout, (expected + "\n").encode())

    def config_fails(self, *args, flags=()):
        result = self.run_config(*args, flags=flags)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def seed(self, path, provider):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_bytes(f"default_provider: {provider}\n".encode())

    def check_selection(self, selected, *alternatives, flags=(), previous=None):
        def snapshot(path):
            return path.read_bytes() if path.exists() else None

        before = {path: snapshot(path) for path in alternatives}
        original = snapshot(selected)
        self.config("path", flags=flags, expected=str(selected))
        self.assertEqual(snapshot(selected), original)
        if previous is None:
            self.config_fails("get", "default_provider", flags=flags)
            self.assertIsNone(snapshot(selected))
        else:
            self.config("get", "default_provider", flags=flags, expected=previous)
        self.config("set", "default_provider", "updated", flags=flags,
                    expected="default_provider = updated")
        self.assertTrue(selected.is_file())
        self.assertNotEqual(selected.read_bytes(), original)
        self.config("path", flags=flags, expected=str(selected))
        self.config("get", "default_provider", flags=flags, expected="updated")
        for path, content in before.items():
            self.assertEqual(snapshot(path), content, str(path))

    def test_flag_forms_override_environment_and_defaults(self):
        env_yaml = self.root / "environment" / "override.yaml"
        split = self.root / "with spaces" / "split.yaml"
        joined = self.root / "with spaces" / "joined.yaml"
        for path, provider in ((env_yaml, "env"), (split, "split"), (joined, "joined"),
                               (self.xdg_yaml, "xdg"), (self.home_yaml, "home")):
            self.seed(path, provider)
        self.env["TERM_LLM_CONFIG"] = str(env_yaml)
        self.check_selection(split, env_yaml, joined, self.xdg_yaml, self.home_yaml,
                             flags=("--config", str(split)), previous="split")
        self.check_selection(joined, env_yaml, split, self.xdg_yaml, self.home_yaml,
                             flags=(f"--config={joined}",), previous="joined")

    def test_environment_override_reports_and_creates_missing_destination(self):
        override = self.root / "custom" / "nested" / "override.yml"
        self.seed(self.xdg_yaml, "xdg")
        self.seed(self.home_yaml, "home")
        self.env["TERM_LLM_CONFIG"] = str(override)
        self.config("path", expected=str(override))
        self.assertFalse(override.parent.exists())
        self.check_selection(override, self.xdg_yaml, self.home_yaml)

    def test_missing_xdg_config_is_canonical_even_with_existing_home_config(self):
        self.seed(self.home_yaml, "home")
        self.config("path", expected=str(self.xdg_yaml))
        self.assertFalse(self.xdg_yaml.parent.exists())
        self.check_selection(self.xdg_yaml, self.home_yaml, self.xdg_yaml.with_suffix(".yml"))

    def test_existing_xdg_yml_then_yaml_precedence(self):
        yml = self.xdg_yaml.with_suffix(".yml")
        self.seed(self.home_yaml, "home")
        self.seed(yml, "yml")
        self.check_selection(yml, self.xdg_yaml, self.home_yaml, previous="yml")
        self.seed(self.xdg_yaml, "yaml")
        self.check_selection(self.xdg_yaml, yml, self.home_yaml, previous="yaml")

    def test_unsafe_canonical_entry_does_not_retarget_access_to_yml(self):
        yml = self.xdg_yaml.with_suffix(".yml")
        self.seed(yml, "legacy")
        original = yml.read_bytes()
        missing = self.root / "missing.yaml"
        self.xdg_yaml.mkdir(mode=0o700)
        for kind in ("directory", "dangling symlink"):
            with self.subTest(kind=kind):
                if kind == "dangling symlink":
                    self.xdg_yaml.rmdir()
                    self.xdg_yaml.symlink_to(missing)
                self.config_fails("get", "default_provider")
                self.config_fails("set", "default_provider", "updated")
                self.assertEqual(yml.read_bytes(), original)
                if kind == "directory":
                    self.assertTrue(self.xdg_yaml.is_dir())
                else:
                    self.assertEqual(self.xdg_yaml.readlink(), missing)
                    self.assertFalse(missing.exists())

    def test_missing_home_config_is_canonical_when_xdg_is_unset(self):
        del self.env["XDG_CONFIG_HOME"]
        self.seed(self.xdg_yaml, "xdg")
        self.config("path", expected=str(self.home_yaml))
        self.assertFalse(self.home_yaml.parent.exists())
        self.check_selection(self.home_yaml, self.xdg_yaml, self.home_yaml.with_suffix(".yml"))

    def test_existing_home_yml_then_yaml_precedence_when_xdg_is_empty(self):
        self.env["XDG_CONFIG_HOME"] = ""
        yml = self.home_yaml.with_suffix(".yml")
        self.seed(self.xdg_yaml, "xdg")
        self.seed(yml, "legacy")
        self.check_selection(yml, self.home_yaml, self.xdg_yaml, previous="legacy")
        self.seed(self.home_yaml, "home")
        self.check_selection(self.home_yaml, yml, self.xdg_yaml, previous="home")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /path/to/term-llm")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
