#!/usr/bin/env python3
"""Exercise multi-file format selection against the isolated Blood CLI."""

import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


BEFORE = {'a.txt': b'quiet alpha\n', 'b.txt': b'quiet beta\n'}
AFTER = {name: data.upper() for name, data in BEFORE.items()}
REPLY = '\n'.join(
    f'[FILE: {name}]\n<<<<<<< SEARCH\n{data.decode()}'
    f'=======\n{AFTER[name].decode()}>>>>>>> REPLACE\n[/FILE]\n'
    for name, data in BEFORE.items()
)
ARGS = ('--dry-run', '-f', 'a.txt', '--file=b.txt', 'uppercase both')
UDIFF_CONFIG = 'edit:\n  diff_format: udiff\n'


def state(root, files):
    targets = {}
    for name in files:
        path = root / name
        st = path.stat()
        targets[name] = (path.read_bytes(), st.st_dev, st.st_ino, st.st_mode,
                         st.st_mtime_ns, st.st_ctime_ns)
    return targets, sorted(root.iterdir())


def check_rejected(exe, label, *flags, files=BEFORE, edit_config=None):
    with Fixture(exe, files, REPLY, edit_config=edit_config) as fx:
        original = state(fx.root, files)
        result = fx.run(*flags, *ARGS)
        assert result.returncode == 1, (label, result)
        assert not fx.requests, (label, 'unsupported format reached provider')
        assert result.stdout == b'', (label, result.stdout)
        diagnostic = result.stderr.lower()
        assert b'udiff' in diagnostic or b'unified diff' in diagnostic, (label, diagnostic)
        assert b'apply?' not in diagnostic, (label, diagnostic)
        assert state(fx.root, files) == original, (label, 'targets or entries changed')


def check_replace_override(exe):
    with Fixture(exe, BEFORE, REPLY, edit_config=UDIFF_CONFIG) as fx:
        original = state(fx.root, BEFORE)
        result = fx.run('--diff-format=replace', *ARGS)
        assert result.returncode == 0, result
        assert len(fx.requests) == 1, len(fx.requests)
        lines = result.stdout.splitlines()
        for name, data in BEFORE.items():
            assert b'--- ' + name.encode() in lines, result.stdout
            assert b'+++ ' + name.encode() in lines, result.stdout
            assert b'-' + data.rstrip(b'\n') in lines, result.stdout
            assert b'+' + AFTER[name].rstrip(b'\n') in lines, result.stdout
        assert b'Apply?' not in result.stdout + result.stderr, result
        assert state(fx.root, BEFORE) == original, 'preview changed targets or entries'


def main():
    if len(sys.argv) != 2:
        sys.exit(f'Usage: python3 -B {sys.argv[0]} ./term-llm')
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_rejected(exe, 'explicit udiff', '--diff-format=udiff')
    check_rejected(exe, 'configured udiff', edit_config=UDIFF_CONFIG)
    # A missing second file must not mask the unsupported-format diagnostic.
    check_rejected(exe, 'udiff with missing target', '--diff-format=udiff',
                   files={'a.txt': BEFORE['a.txt']})
    check_replace_override(exe)
    print('OK: multi-file udiff is rejected; explicit replace overrides YAML and previews both')


if __name__ == '__main__':
    main()
