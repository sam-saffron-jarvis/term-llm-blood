#!/usr/bin/env python3
"""Config creation and block insertion: python3 -B tests/config/test_scalar_create.py /absolute/term-llm."""

from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


BINARY = None


class ConfigCreateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="blood-a51-create-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.xdg = self.root / "missing" / "xdg"
        self.env = {
            "PATH": "/usr/bin:/bin",
            "XDG_CONFIG_HOME": str(self.xdg),
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
            "LC_ALL": "C.UTF-8",
        }
        for key in ("HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                    "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = self.root / key.lower()
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)
        self.config = self.xdg / "term-llm" / "config.yaml"

    def invoke(self, *args):
        return subprocess.run(
            [BINARY, "config", *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
        )

    def success(self, expected, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.stderr, "")

    def set_value(self, key, value):
        self.success(f"{key} = {value}\n", "set", key, value)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.success(f"{value}\n", "get", key)

    def write_config(self, contents):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(contents)
        self.config.chmod(0o640)

    def test_missing_xdg_tree(self):
        self.success(f"{self.config}\n", "path")
        missing = self.invoke("get", "providers.fixture.model")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, "")
        self.assertFalse(self.xdg.parent.exists())

        self.set_value("providers.fixture.model", "0012")
        self.assertIn(b'"0012"', self.config.read_bytes())
        for directory in (self.xdg.parent, self.xdg, self.config.parent):
            with self.subTest(directory=directory.name):
                self.assertTrue(directory.is_dir())
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode) & 0o077, 0)

    def test_empty_or_comment_only_file(self):
        for contents in (b"", b"# synthetic header\n\n# final comment without newline"):
            with self.subTest(contents=contents):
                self.write_config(contents)
                self.set_value("sessions.enabled", "false")
                if contents:
                    self.assertTrue(self.config.read_bytes().startswith(contents + b"\n"))

    def test_add_missing_fields_inside_existing_blocks(self):
        original = (
            b"# synthetic header\n"
            b"providers: # provider settings\n"
            b"  fixture: # present provider\n"
            b"    timeout: 24 # untouched\n"
            b"ask:\n"
            b"  max_turns: 3 # keep this\n"
            b"  instructions: >-\n"
            b"    Keep this unrelated\n"
            b"    multiline text.\n"
            b"exec: {suggestions: 9}\n"
        )
        self.write_config(original)
        self.config.parent.chmod(0o750)

        self.set_value("providers.fixture.model", "new:model")
        self.set_value("providers.another.model", "other/model")
        self.set_value("ask.model", "ask-model")
        self.success("new:model\n", "get", "providers.fixture.model")
        self.success("other/model\n", "get", "providers.another.model")
        self.success("3\n", "get", "ask.max_turns")
        self.success("9\n", "get", "exec.suggestions")
        self.assertEqual(stat.S_IMODE(self.config.parent.stat().st_mode), 0o750)

        updated = iter(self.config.read_bytes().splitlines(keepends=True))
        for line in original.splitlines(keepends=True):
            self.assertIn(line, updated, "original lines must survive in order")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    BINARY = sys.argv.pop()
    unittest.main()
