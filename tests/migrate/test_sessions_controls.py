#!/usr/bin/env python3
"""Check the real offline session migrator with synthetic private copies only."""

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time


SIDECARS = ('-wal', '-shm', '-journal')

# The v49 reconciliation can leave an empty steering table alongside v50's
# old interjections table. Later canonical objects are tolerated where already
# present. This portable v50 input starts from db init and restores that exact
# old table; v56 must backfill its queue or refuse if both queues have data.
INTERJECTIONS = """
DROP TABLE session_spill_counters;
UPDATE schema_version SET version=50;
CREATE TABLE session_pending_interjections (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    message TEXT NOT NULL,
    display_text TEXT NOT NULL DEFAULT '',
    attachment_summary TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (session_id, id)
);
CREATE INDEX idx_session_pending_interjections_order
    ON session_pending_interjections(session_id, created_at, id);
INSERT INTO session_pending_interjections(session_id,id,message,display_text,created_at) VALUES
    ('control','second','{"role":"user","parts":[]}','second text','2026-01-20 08:00:00'),
    ('control','first','{"role":"user","parts":[]}','first text','2026-01-20 08:00:00');
"""


def snapshot(path):
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_mtime_ns, path.read_bytes())


def clone(source, dest, sql=''):
    shutil.copyfile(source, dest)
    dest.chmod(0o600)
    if sql:
        revise(dest, sql)
    return dest


def revise(path, sql):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(sql)


def rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        return db.execute(sql).fetchall()


class Offline:
    def __init__(self, cli, root):
        self.root = root
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        # Neither Go executable is copied, and the launched CLI can only
        # resolve programs from its otherwise empty executable directory.
        self.binary = Path(shutil.copyfile(cli, bindir / 'term-llm'))
        self.binary.chmod(0o700)
        self.home = root / 'home'
        self.home.mkdir(mode=0o700)
        for name in ('workspace', 'config', 'data', 'cache', 'state', 'runtime', 'tmp'):
            (root / name).mkdir(mode=0o700)
        self.env = dict(PATH=str(bindir), HOME=str(self.home), LC_ALL='C',
                        XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                        XDG_CACHE_HOME=str(root / 'cache'), XDG_STATE_HOME=str(root / 'state'),
                        XDG_RUNTIME_DIR=str(root / 'runtime'), TMPDIR=str(root / 'tmp'),
                        TERM_LLM_SKIP_UPDATE_CHECK='1')
        self.deadline = time.monotonic() + 75

    def cli(self, command, *paths):
        remaining = self.deadline - time.monotonic()
        assert remaining > 0, 'offline control time budget exceeded'
        return subprocess.run([self.binary, 'db', command, 'sessions', *paths],
                              cwd=self.root / 'workspace', env=self.env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=min(5, remaining))

    def refuses(self, label, source, dest):
        directories = {source.parent, dest.parent}
        # Check all entries in these disposable directories, not just dest:
        # a failed migration must not leak a staging directory or a sidecar.
        entries = {p: set(p.iterdir()) for p in directories}
        preserved = {path for path in (source, dest) if path.exists()}
        preserved.update(side for path in (source, dest) for suffix in SIDECARS
                         if (side := path.with_name(path.name + suffix)).exists())
        before = {path: snapshot(path) for path in preserved}
        result = self.cli('migrate', source, dest)
        assert result.returncode > 0 and 'migration refused' in result.stderr, (label, result)
        assert not result.stdout.strip(), (label, result.stdout)
        assert entries == {p: set(p.iterdir()) for p in directories}, (label, 'leftover paths')
        assert before == {path: snapshot(path) for path in preserved}, (label, 'mutated input')

    def upgrades(self, source, dest):
        before = snapshot(source)
        entries = set(dest.parent.iterdir())
        result = self.cli('migrate', source, dest)
        assert result.returncode == 0 and 'sessions schema v87 OK' in result.stdout, result
        assert set(dest.parent.iterdir()) == entries | {dest}, 'unexpected published paths'
        assert snapshot(source) == before, 'source changed after successful migration'
        assert dest.stat().st_ino != before[1] or dest.stat().st_dev != before[0]
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600 and dest.stat().st_nlink == 1
        assert rows(dest, 'SELECT id,version FROM schema_version') == [(1, 87)]
        assert rows(dest, 'PRAGMA integrity_check') == [('ok',)]
        assert rows(dest, 'PRAGMA foreign_key_check') == []
        checked = self.cli('check', dest)
        assert checked.returncode == 0, checked
        assert set(dest.parent.iterdir()) == entries | {dest}, 'check left unexpected paths'


def check(binary):
    with tempfile.TemporaryDirectory(prefix='b8a-ctl-', dir='/tmp') as tmp:
        lab = Offline(binary, Path(tmp))
        dbdir = lab.root / 'copies'
        dbdir.mkdir(mode=0o700)
        current = dbdir / 'fresh.db'
        result = lab.cli('init', current)
        assert result.returncode == 0 and 'sessions schema v87 OK' in result.stdout, result
        revise(current, """
            INSERT INTO sessions(id,provider,model) VALUES('control','synthetic','example');
            INSERT INTO messages(id,session_id,role,parts,text_content,sequence)
                VALUES(42,'control','user','[]','controltoken for indexing',0);
        """)
        source86 = clone(current, dbdir / 'v86.db', """
            DROP TABLE session_spill_counters;
            UPDATE schema_version SET version=86;
        """)
        dest = dbdir / 'result.db'

        for name, sql in (
            ('future', 'UPDATE schema_version SET version=88;'),
            ('negative', 'UPDATE schema_version SET version=-1;'),
            ('text-marker', "UPDATE schema_version SET version='unknown';"),
            ('fractional-marker', 'UPDATE schema_version SET version=85.5;'),
            ('conflicting-markers', 'DROP TABLE schema_version; CREATE TABLE schema_version '
                                    '(version INTEGER NOT NULL); INSERT INTO schema_version VALUES (85),(86);'),
            ('malformed-marker', 'DROP TABLE schema_version; CREATE TABLE schema_version '
                                  '(not_version INTEGER NOT NULL); INSERT INTO schema_version VALUES (86);'),
            ('wrong-application', 'PRAGMA application_id=17;'),
            ('wrong-user-version', 'PRAGMA user_version=1;'),
            ('missing-singleton', 'DROP TABLE schema_version; CREATE TABLE schema_version '
                                  '(version INTEGER NOT NULL); INSERT INTO schema_version VALUES(86);'),
            ('unexpected-trigger', 'DROP TRIGGER messages_ai; CREATE TRIGGER messages_ai '
                                   'AFTER INSERT ON messages BEGIN SELECT 1; END;'),
            ('counterfeit-shadow', 'CREATE TABLE messages_fts_unrelated(value TEXT);'),
            ('partial-overlay', 'ALTER TABLE sessions ADD COLUMN kind TEXT;'),
            ('missing-baseline', 'DROP TABLE messages;'),
            ('missing-object', 'DROP TABLE session_plans;'),
            ('broken-fk', "INSERT INTO session_plans(session_id,snapshot) VALUES ('missing','{}');"),
        ):
            source = clone(source86, dbdir / (name + '.db'), sql)
            lab.refuses(name, source, dest)

        bad_fts = clone(source86, dbdir / 'stale-fts.db', """
            INSERT INTO messages_fts(messages_fts,rowid,text_content)
                VALUES('delete',42,'controltoken for indexing');
        """)
        # The SQLite database and FK graph are valid, but MATCH no longer
        # reflects its content table. This is not a missing-schema control.
        assert rows(bad_fts, 'PRAGMA integrity_check') == [('ok',)]
        assert rows(bad_fts, 'PRAGMA foreign_key_check') == []
        assert rows(bad_fts, "SELECT rowid FROM messages_fts('controltoken')") == []
        assert rows(bad_fts, 'SELECT text_content FROM messages WHERE id=42') == [
            ('controltoken for indexing',)]
        lab.refuses('stale external-content FTS', bad_fts, dest)

        dest.write_bytes(b'pre-existing destination\n')
        dest.chmod(0o600)
        lab.refuses('existing destination', source86, dest)
        dest.unlink()
        for path in (source86, dest):
            for suffix in SIDECARS:
                side = path.with_name(path.name + suffix)
                side.write_bytes(b'leftover synthetic SQLite companion\n')
                side.chmod(0o600)
                lab.refuses(f'{path.name} {suffix}', source86, dest)
                side.unlink()

        link = dbdir / 'link'
        link.symlink_to(source86)
        lab.refuses('source symlink', link, dest)
        link.unlink()
        link.hardlink_to(source86)
        lab.refuses('multiple links', source86, dest)
        link.unlink()
        source86.chmod(0o640)
        lab.refuses('non-private source', source86, dest)
        source86.chmod(0o600)
        dbdir.chmod(0o750)
        lab.refuses('non-private destination directory', source86, dest)
        dbdir.chmod(0o700)
        lab.upgrades(source86, dest)
        assert rows(dest, "SELECT rowid FROM messages_fts('controltoken')") == [(42,)]

        old = clone(current, dbdir / 'steering-v50.db', INTERJECTIONS)
        conflict = clone(old, dbdir / 'steering-conflict.db', """
            INSERT INTO session_pending_steering(session_id,id,message,acceptance_sequence)
                VALUES('control','new','{"role":"user","parts":[]}',1);
        """)
        # Both copies pass the preflight integrity/FK checks. A single row in
        # the newer table makes v56 refuse instead of discarding either queue.
        for src in (old, conflict):
            assert rows(src, 'PRAGMA integrity_check') == [('ok',)]
            assert rows(src, 'PRAGMA foreign_key_check') == []
        steering = dbdir / 'steering-v87.db'
        lab.refuses('v56 steering conflict after v51–55', conflict, steering)
        lab.upgrades(old, steering)
        assert rows(steering, """SELECT id,message,display_text,origin,acceptance_sequence
            FROM session_pending_steering ORDER BY acceptance_sequence""") == [
            ('first', '{"role":"user","parts":[]}', 'first text', 'legacy_unknown', 1),
            ('second', '{"role":"user","parts":[]}', 'second text', 'legacy_unknown', 2),
        ]
        assert rows(steering, 'SELECT session_id,sequence FROM session_steering_sequence') == [('control', 2)]
        assert rows(steering, "SELECT count(*) FROM sqlite_schema WHERE name='session_pending_interjections'") == [(0,)]
        assert sorted(p.name for p in lab.binary.parent.iterdir()) == ['term-llm']


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit('usage: python3 -B tests/migrate/test_sessions_controls.py /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: native session migration safeguards and paired data-preserving upgrades')
