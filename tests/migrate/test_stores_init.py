#!/usr/bin/env python3
"""Database init creates private files and never replaces existing ones."""

import stat
import sys

from stores_fixture import Lab


def main(binary):
    for kind in ('jobs', 'proxy', 'sessions'):
        with Lab(binary) as lab:
            result = lab.check(kind)
            assert result.returncode != 0, (kind, result)
            assert not lab.path.exists() and not lab.path.is_symlink(), (kind, lab.path)

            lab.init(kind)
            info = lab.path.lstat()
            assert stat.S_ISREG(info.st_mode), (kind, info)
            assert stat.S_IMODE(info.st_mode) == 0o600, (kind, info)
            original = lab.path.read_bytes()
            assert original.startswith(b'SQLite format 3\x00'), kind

            result = lab.cli('db', 'init', kind, str(lab.path))
            assert result.returncode != 0, (kind, result)
            after = lab.path.lstat()
            assert (after.st_dev, after.st_ino, after.st_mode) == (
                info.st_dev, info.st_ino, info.st_mode,
            ), (kind, after)
            assert lab.path.read_bytes() == original, kind

            existing = lab.root / 'existing'
            marker = b'keep this file intact\n'
            with existing.open('xb') as out:
                out.write(marker)
            result = lab.cli('db', 'init', kind, str(existing))
            assert result.returncode != 0, (kind, result)
            assert existing.read_bytes() == marker, kind


if __name__ == '__main__':
    main(sys.argv[1])
