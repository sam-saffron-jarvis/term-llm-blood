#!/usr/bin/env python3
"""Reject ambiguous or invalid config YAML without exposing or replacing it."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
FILE_MARKER = b'a51-synthetic-yaml-body'
PATH_MARKER = b'a51-synthetic-config-path'
VALUE_MARKER = b'a51-synthetic-edit-value'
BASE = (b'ask: {model: fixture-old}\n'
        b'extension: ' + FILE_MARKER + b'\n')


class InvalidYamlTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='a51-invalid-', dir='/tmp')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        for name in ('home', 'config', 'tmp'):
            (self.root / name).mkdir(mode=0o700)
        self.config = self.root / (PATH_MARKER.decode() + '.yaml')
        self.env = {
            'HOME': str(self.root / 'home'),
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'TMPDIR': str(self.root / 'tmp'),
            'PATH': '/usr/bin:/bin',
            'TERM_LLM_SKIP_UPDATE_CHECK': '1',
            'TERM_LLM_OFFLINE': '1',
        }

    def cli(self, *args):
        return subprocess.run(
            [str(BINARY), '--config', str(self.config), 'config', *args],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5,
        )

    def write(self, source):
        self.config.write_bytes(source)
        self.config.chmod(0o600)

    def assert_rejected(self, *args):
        before = self.config.stat()
        original = self.config.read_bytes()
        result = self.cli(*args)
        self.assertEqual(self.config.read_bytes(), original, 'input bytes changed')
        after = self.config.stat()
        self.assertEqual(
            (after.st_dev, after.st_ino, after.st_mode, after.st_mtime_ns),
            (before.st_dev, before.st_ino, before.st_mode, before.st_mtime_ns),
            'rejected operation touched or replaced the file',
        )
        self.assertGreater(result.returncode, 0, 'expected a clean failure')
        self.assertEqual(result.stdout, b'', 'rejected operation wrote to stdout')
        self.assertTrue(result.stderr.strip(), 'missing error diagnostic')
        for marker in (FILE_MARKER, PATH_MARKER, VALUE_MARKER, b'fixture-old'):
            self.assertNotIn(marker, result.stderr, 'error disclosed fixture data')

    def test_normal_yaml_control(self):
        # The same key and unrelated field are usable in a normal single document.
        source = b'---\n' + BASE + b'items: [{one: 1}, {one: 2}]\n...\n'
        self.write(source)
        result = self.cli('get', 'ask.model')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'fixture-old\n')
        new = VALUE_MARKER.decode()
        result = self.cli('set', 'ask.model', new)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'ask.model = ' + VALUE_MARKER + b'\n')
        self.assertEqual(self.config.read_bytes(), source.replace(
            b'fixture-old', b'"' + VALUE_MARKER + b'"',
        ))

    def test_invalid_documents(self):
        # Most bad constructs appear after the target, so checking only the
        # requested scalar or returning early on a match cannot pass this test.
        cases = {
            'sequence root': b'- ask: {model: ' + FILE_MARKER + b'}\n',
            'scalar root': FILE_MARKER + b'\n',
            'unterminated flow': BASE + b'extra: [1, 2\n',
            'unindented trailing scalar': BASE + FILE_MARKER + b'\n',
            'second document': BASE + b'---\nask: {model: other}\n',
            'empty second document': BASE + b'---\n...\n',
            'duplicate parent map': BASE + b'ask: {max_turns: 4}\n',
            'duplicate leaf': b'ask: {model: fixture-old, model: ' + FILE_MARKER + b'}\n',
            'duplicate decoded key': BASE + b'"\\u0061sk": {model: other}\n',
            'duplicate inside unrelated sequence': BASE + b'items: [{one: 1, one: 2}]\n',
            'unused scalar anchor': BASE + b'opaque: &fixture plain\n',
            'anchor alias pair': BASE + b'opaque: &fixture {a: b}\nother: *fixture\n',
            'undefined alias': BASE + b'opaque: *fixture\n',
            'merge without anchor': BASE + b'opaque: {<<: {a: b}}\n',
            'custom tag': BASE + b'opaque: !fixture plain\n',
            'complex key': BASE + b'? [one, two]\n: extra\n',
            'invalid UTF-8': BASE + b'# \xff\n',
            'NUL': BASE + b'# \x00\n',
            'over one MiB': BASE + b'#' + b'x' * (1024 * 1024 - len(BASE)),
        }
        for name, source in cases.items():
            with self.subTest(case=name):
                self.write(source)
                self.assert_rejected('get', 'ask.model')
                self.assert_rejected('set', 'ask.model', VALUE_MARKER.decode())

    def test_non_scalar_targets_and_non_mapping_parents(self):
        for source in (
            b'ask: {model: {name: opaque}}\n',
            b'ask: {model: [opaque]}\n',
            b'ask: ' + FILE_MARKER + b'\n',
            b'ask: [opaque]\n',
            b'ask: null\n',
            b'providers: {example: ' + FILE_MARKER + b'}\n',
        ):
            key = 'providers.example.model' if source.startswith(b'providers:') else 'ask.model'
            with self.subTest(source=source):
                self.write(source)
                self.assert_rejected('get', key)
                self.assert_rejected('set', key, VALUE_MARKER.decode())

    def test_missing_and_null_reads(self):
        for source in (b'ask: {}\n', b'ask: {model: null}\n', b'ask:\n  model:\n'):
            with self.subTest(source=source):
                self.write(source)
                self.assert_rejected('get', 'ask.model')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    BINARY = Path(sys.argv.pop()).resolve(strict=True)
    unittest.main()
