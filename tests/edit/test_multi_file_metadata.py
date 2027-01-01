#!/usr/bin/env python3
"""Check metadata and cleanup after a real two-file PTY approval."""
from pathlib import Path
import stat
import sys

from multi_file_edit_fixture import Fixture


FIRST = 'left/a.txt'
SECOND = 'right/b.txt'
BEFORE = {FIRST: b'quiet alpha\nkeep this line\n', SECOND: b'quiet beta'}
AFTER = {FIRST: b'LOUD ALPHA\nkeep this line\n', SECOND: b'LOUD BETA'}
MODES = {FIRST: 0o640, SECOND: 0o751}
REPLY = f'''[FILE: {FIRST}]
<<<<<<< SEARCH
quiet alpha
=======
LOUD ALPHA
>>>>>>> REPLACE
[/FILE]

[FILE: {SECOND}]
<<<<<<< SEARCH
quiet beta
=======
LOUD BETA
>>>>>>> REPLACE
[/FILE]
'''


def metadata(path):
    info = path.stat()
    return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def check_apply(exe):
    with Fixture(exe, BEFORE, REPLY) as fx:
        paths = {name: fx.root / name for name in BEFORE}
        for name, path in paths.items():
            path.parent.chmod(0o700)
            path.chmod(MODES[name])
        original = {name: metadata(path) for name, path in paths.items()}
        assert {name: values[2] for name, values in original.items()} == MODES

        with fx.pty('--diff-format=replace', '-f', FIRST, '-f', SECOND,
                    'Capitalize both opening lines', rows=60, cols=100) as cli:
            for visible in (f'+++ {FIRST}'.encode(), b'-quiet alpha', b'+LOUD ALPHA',
                            f'+++ {SECOND}'.encode(), b'-quiet beta', b'+LOUD BETA',
                            b'Apply? y/n'):
                cli.expect(visible)
            assert len(fx.requests) == 1
            for name, path in paths.items():
                assert path.read_bytes() == BEFORE[name], name
                assert metadata(path) == original[name], name
            cli.send(b'y')
            status, output = cli.finish()

        assert status == 0, (status, output)
        assert len(fx.requests) == 1
        for name, path in paths.items():
            assert path.read_bytes() == AFTER[name], name
            assert metadata(path) == original[name], (name, metadata(path), original[name])
        entries = {path.relative_to(fx.root).as_posix() for path in fx.root.rglob('*')}
        assert entries == set(paths) | {'left', 'right'}, entries


if __name__ == '__main__':
    check_apply(str(Path(sys.argv[1]).resolve(strict=True)))
    print('OK: approved both files, preserved owner/group and modes, and cleaned up')
