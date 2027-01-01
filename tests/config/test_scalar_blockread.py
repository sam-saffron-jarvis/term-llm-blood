#!/usr/bin/env python3
"""A51: read decoded block scalars without allowing block-scalar replacement."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BlockRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="a51-blockread-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = self.root / var.lower()
            directory.mkdir(mode=0o700)
            self.env[var] = str(directory)
        self.config = Path(self.env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        self.config.parent.mkdir(mode=0o700)

    def fixture(self, source):
        self.config.write_bytes(source)
        self.config.chmod(0o600)

    def cli(self, *args):
        return subprocess.run(
            [str(EXE), "config", *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )

    def expect_success(self, output, *args):
        result = self.cli(*args)
        self.assertEqual((result.returncode, result.stdout), (0, output), result.stderr)

    def expect_failure(self, *args):
        result = self.cli(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def test_default_provider(self):
        for value in (b"fixture\n", b"|-\n  fixture\n", b">-\n  fixture\n"):
            with self.subTest(value=value):
                self.fixture(b"default_provider: " + value)
                self.expect_success(b"fixture\n", "get", "default_provider")

    def test_nested_typed_values(self):
        self.fixture(b"providers:\n  fixture:\n    model: |-\n      fixture-model\n"
                     b"sessions:\n  enabled: >-\n    false\n"
                     b"exec:\n  suggestions: |-\n    4\n")
        for key, value in (("providers.fixture.model", b"fixture-model\n"),
                           ("sessions.enabled", b"false\n"), ("exec.suggestions", b"4\n")):
            with self.subTest(key=key):
                self.expect_success(value, "get", key)

    def test_invalid_decoded_values(self):
        for key, source in (
            ("default_provider", b"default_provider: |\n  fixture\n"),
            ("default_provider", b"default_provider: >-\n  fixture\n  model\n"),
            ("sessions.enabled", b"sessions:\n  enabled: |-\n    yes\n"),
            ("exec.suggestions", b"exec:\n  suggestions: >-\n    04\n"),
        ):
            with self.subTest(source=source):
                self.fixture(source)
                self.expect_failure("get", key)

    def test_block_edit_rejected_but_neighbor_edit_works(self):
        for style in (b"|-", b">-"):
            with self.subTest(style=style):
                source = (b"default_provider: " + style + b"\n  fixture\n"
                          b"exec:\n  suggestions: 4 # Keep this note.\n")
                self.fixture(source)
                self.expect_failure("set", "default_provider", "replacement")
                self.assertEqual(self.config.read_bytes(), source)
                self.expect_success(b"exec.suggestions = 5\n", "set", "exec.suggestions", "5")
                self.assertEqual(self.config.read_bytes(), source.replace(b": 4", b": 5"))
                self.expect_success(b"5\n", "get", "exec.suggestions")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_scalar_blockread.py /absolute/path/to/term-llm")
    EXE = Path(sys.argv[1])
    unittest.main(argv=sys.argv[:1], verbosity=2)
