#!/usr/bin/env python3
"""Exercise the offline proxy migration boundary with only the Blood CLI installed."""

from contextlib import closing
from pathlib import Path
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time


SIDECARS = ('-wal', '-shm', '-journal')
STATUS = 'proxy schema v17 OK'


def snapshot(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        contents = os.readlink(path)
    elif stat.S_ISREG(info.st_mode):
        contents = path.read_bytes()
    else:
        contents = None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_mtime_ns, contents)


def write(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def revise(path, sql):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(sql)


def clone(src, dest, sql):
    write(dest, src.read_bytes())
    revise(dest, sql)
    return dest


def rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        return db.execute(sql).fetchall()


class Offline:
    def __init__(self, binary, root):
        for name in ('bin', 'empty-path', 'workspace', 'home', 'config', 'data', 'cache',
                     'state', 'runtime', 'tmp', 'input', 'output'):
            (root / name).mkdir(mode=0o700)
        self.binary = root / 'bin' / 'term-llm'
        shutil.copyfile(binary, self.binary)
        self.binary.chmod(0o700)
        self.workspace = root / 'workspace'
        self.env = dict(PATH=str(root / 'empty-path'), HOME=str(root / 'home'), LC_ALL='C',
                        XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                        XDG_CACHE_HOME=str(root / 'cache'), XDG_STATE_HOME=str(root / 'state'),
                        XDG_RUNTIME_DIR=str(root / 'runtime'), TMPDIR=str(root / 'tmp'),
                        TERM_LLM_SKIP_UPDATE_CHECK='1')
        self.deadline = time.monotonic() + 75

    def run(self, command, *paths):
        remaining = self.deadline - time.monotonic()
        assert remaining > 0, 'offline control time budget exceeded'
        return subprocess.run([self.binary, 'db', command, 'proxy', *paths], cwd=self.workspace,
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=min(5, remaining))

    def refuses(self, reason, source, dest):
        # Includes sidecars, symlinks and private staging paths, not just dest.
        def contents():
            return {item: snapshot(item) for folder in {source.parent, dest.parent}
                    for item in folder.iterdir()}

        before = contents()
        result = self.run('migrate', source, dest)
        assert result.returncode > 0 and not result.stdout.strip(), (reason, result)
        assert 'migration refused' in result.stderr, (reason, result)
        assert contents() == before, (reason, 'unexpected storage change')

    def upgrades(self, source, dest):
        before = snapshot(source)
        input_paths, output_paths = set(source.parent.iterdir()), set(dest.parent.iterdir())
        result = self.run('migrate', source, dest)
        assert result.returncode == 0 and result.stdout.strip() == STATUS, result
        assert snapshot(source) == before, 'source modified by migration'
        assert snapshot(dest)[:2] != before[:2], 'output aliases the source'
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600 and dest.stat().st_nlink == 1
        checked = self.run('check', dest)
        assert checked.returncode == 0 and checked.stdout.strip() == STATUS, checked
        assert rows(dest, 'PRAGMA user_version') == [(17,)]
        assert rows(dest, 'PRAGMA integrity_check') == [('ok',)]
        assert rows(dest, 'PRAGMA foreign_key_check') == []
        assert set(source.parent.iterdir()) == input_paths
        assert set(dest.parent.iterdir()) == output_paths | {dest}, 'unpublished files left behind'


def check(binary):
    with tempfile.TemporaryDirectory(prefix='b8b-ctl-', dir='/tmp') as tmp:
        root = Path(tmp)
        lab = Offline(binary, root)
        inputs, outputs = root / 'input', root / 'output'
        fresh, old, dest = inputs / 'fresh.db', inputs / 'v15.db', outputs / 'new.db'
        result = lab.run('init', fresh)
        assert result.returncode == 0 and result.stdout.strip() == STATUS, result

        # Invert precisely the two additive schema changes in pinned Go v16/v17
        # (no v17 seed runs on init), then populate this disposable v15 input.
        # The independent pinned corpus and matrix are separate tests.
        current_slot = int(time.time()) // 900
        clone(fresh, old, f"""
            DROP TABLE spend_rollup;
            DROP TABLE spend_renames;
            PRAGMA user_version=15;
            INSERT INTO callers(id,name,hash,created) VALUES('test-id','control','inert-marker',2);
            INSERT INTO money_rollup VALUES
              ({current_slot},'','','','USD',0,'req','',5,1,0,0,0,0,0,0,0,0,0,0,0,0,0,1),
              ({current_slot - 1},'','','','USD',0,'req','',5,1,0,0,0,0,0,0,0,0,0,0,0,0,0,1),
              ({current_slot - 2},'test-id','','','USD',0,'req','',5,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0),
              ({current_slot - 40 * 96},'','','','USD',0,'req','',5,1,0,0,0,0,0,0,0,0,0,0,0,0,0,1);
            INSERT INTO money_rollup_dirty VALUES({current_slot - 1}, x'010203');
        """)

        for name, sql in (
            ('future', 'PRAGMA user_version=18;'),
            ('negative', 'PRAGMA user_version=-1;'),
            ('unversioned', 'PRAGMA user_version=0;'),
            ('foreign-app', 'PRAGMA application_id=123;'),
            ('invalid-config', "UPDATE configuration SET data='broken JSON' WHERE id=1;"),
            ('invalid-revision', "UPDATE configuration SET revision='invalid' WHERE id=1;"),
            ('incomplete-current', 'DROP INDEX requests_outcome;'),
            ('incompatible-revocation', 'DROP TRIGGER mcp_revoke; CREATE TRIGGER mcp_revoke '
                                        'AFTER UPDATE OF revoked ON callers BEGIN SELECT 1; END;'),
        ):
            lab.refuses(name, clone(fresh, inputs / (name + '.db'), sql), dest)

        corrupt = inputs / 'corrupt.db'
        write(corrupt, b'not a SQLite database\n' * 12)
        lab.refuses('non-SQLite bytes', corrupt, dest)

        # Good SQLite files: one conflicts with the last schema transition;
        # the other cannot satisfy the final shape even if the SQL succeeds.
        for name, sql in (
            ('v17-conflict', "CREATE TABLE spend_rollup(staged TEXT);"
                             "INSERT INTO spend_rollup VALUES('preserve me');"),
            ('post-upgrade-shape', 'DROP INDEX requests_outcome;'),
        ):
            broken = clone(old, inputs / (name + '.db'), sql)
            assert rows(broken, 'PRAGMA integrity_check') == [('ok',)]
            assert rows(broken, 'PRAGMA user_version') == [(15,)]
            lab.refuses(name, broken, dest)

        write(dest, b'pre-existing output\n')
        lab.refuses('existing output', old, dest)
        dest.unlink()
        dest.symlink_to(outputs / 'absent')
        lab.refuses('dangling output symlink', old, dest)
        dest.unlink()
        lab.refuses('in-place upgrade', old, old)

        for path in (old, dest):
            for suffix in SIDECARS:
                sidecar = path.with_name(path.name + suffix)
                write(sidecar, b'synthetic sidecar\n')
                lab.refuses(f'{path.name}{suffix}', old, dest)
                sidecar.unlink()

        link = inputs / 'link.db'
        link.symlink_to(old)
        lab.refuses('source symlink', link, dest)
        link.unlink()
        link.hardlink_to(old)
        lab.refuses('hardlinked source', old, dest)
        link.unlink()
        old.chmod(0o640)
        lab.refuses('non-private source', old, dest)
        old.chmod(0o600)
        outputs.chmod(0o750)
        lab.refuses('non-private output directory', old, dest)
        outputs.chmod(0o700)

        # Positive control: exactly the same source/output are usable once the
        # storage guards are satisfied. v17 must dirty only recent totals and
        # leave already staged work in place; the original stays at v15.
        lab.upgrades(old, dest)
        assert rows(old, 'PRAGMA user_version') == [(15,)]
        assert rows(dest, 'SELECT id,name,created FROM callers') == [('test-id', 'control', 2)]
        assert rows(dest, 'SELECT count(*) FROM money_rollup') == [(4,)]
        assert rows(dest, 'SELECT slot,length(revision) FROM money_rollup_dirty ORDER BY slot') == [
            (current_slot - 1, 3), (current_slot, 16),
        ]
        assert rows(dest, 'SELECT hex(revision) FROM money_rollup_dirty WHERE length(revision)=3') == [
            ('010203',),
        ]
        assert sorted(p.name for p in lab.binary.parent.iterdir()) == ['term-llm']
        assert not list((root / 'empty-path').iterdir())


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit('usage: python3 -B tests/migrate/test_proxy_controls.py /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: standalone proxy migration preserves data and refuses invalid or unsafe copies')
