#!/usr/bin/env python3
"""Blood batch edit must reject duplicate and unsafe paths before provider I/O."""
from pathlib import Path
import os
import stat
import sys

from multi_file_edit_fixture import Fixture


FIRST = 'a.txt'
SECOND = 'b.txt'
ORIGIN = 'origin.txt'
FILES = {
    FIRST: b'path-canary-alpha-5042\npath-canary-alpha-9115\n',
    SECOND: b'path-canary-beta-2821\n',
    ORIGIN: b'path-canary-origin-7153\n',
}
REPLY = f'''[FILE: {FIRST}]
<<<<<<< SEARCH
path-canary-alpha-5042
=======
updated alpha
>>>>>>> REPLACE
[/FILE]

[FILE: {SECOND}]
<<<<<<< SEARCH
path-canary-beta-2821
=======
updated beta
>>>>>>> REPLACE
[/FILE]
'''
REQUEST = 'Update the opening lines.'


def workspace_state(root):
    """Capture names, identity and bytes, without following symlinks."""
    state = {}
    for path in (root, *root.iterdir()):
        info = path.lstat()
        content = None
        if stat.S_ISREG(info.st_mode):
            content = path.read_bytes()
        elif stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        state[path.relative_to(root)] = (
            info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns, content,
        )
    return state


def check_distinct_targets(exe):
    # Ensure a command that rejects *all* batches cannot pass the negatives.
    with Fixture(exe, FILES, REPLY) as fx:
        before = workspace_state(fx.root)
        result = fx.run('--diff-format=replace', '--dry-run',
                        '-f', FIRST, f'--file={SECOND}', REQUEST)
        assert result.returncode == 0, ('valid batch status', result.returncode)
        assert fx.posted.is_set() and len(fx.requests) == 1, 'valid batch missed provider'
        assert b'+updated alpha' in result.stdout and b'+updated beta' in result.stdout, (
            'valid batch did not preview both edits'
        )
        assert workspace_state(fx.root) == before, 'valid preview changed workspace'


def check_denied(exe, case):
    with Fixture(exe, FILES, REPLY) as fx:
        first, second = FIRST, FIRST
        hints = (b'duplicate', b'same file', b'repeated')
        if case == 'dot alias':
            second = f'./{FIRST}'
        elif case == 'absolute alias':
            second = str(fx.root / FIRST)
        elif case == 'differing ranges':
            first, second = f'{FIRST}:1-1', f'{FIRST}:2-2'
        elif case == 'symlink second':
            second = 'alias.txt'
            (fx.root / second).symlink_to(ORIGIN)
            hints = (b'link', b'unsafe', b'inaccessible')
        elif case == 'hardlink second':
            second = 'alias.txt'
            os.link(fx.root / ORIGIN, fx.root / second)
            hints = (b'link', b'unsafe', b'inaccessible')

        before = workspace_state(fx.root)
        result = fx.run('--diff-format=replace', '-f', first, f'--file={second}', REQUEST)
        assert workspace_state(fx.root) == before, (case, 'workspace names or contents changed')
        assert not fx.posted.is_set() and not fx.requests, (case, 'unexpected provider request')
        assert result.returncode == 1, (case, 'wrong denial status', result.returncode)
        assert result.stdout == b'', (case, 'denial produced stdout')
        assert 0 < len(result.stderr) <= 4096, (case, 'missing or oversized diagnostic')
        diagnostic = result.stderr.lower()
        assert not any(line in diagnostic for body in FILES.values()
                       for line in body.splitlines()), (case, 'target bytes in diagnostic')
        assert any(hint in diagnostic for hint in hints), (case, 'wrong denial diagnostic')


if __name__ == '__main__':
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_distinct_targets(exe)
    for case in ('identical labels', 'dot alias', 'absolute alias', 'differing ranges',
                 'symlink second', 'hardlink second'):
        check_denied(exe, case)
    print('OK: alias and second-link denials precede provider I/O and preserve workspace')
