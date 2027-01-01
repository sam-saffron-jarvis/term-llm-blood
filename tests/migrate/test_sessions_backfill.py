"""Native offline migration of populated v2 and v26 sessions with no Go helper."""

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from session_schema_rows import add_message, create


FIRST = '2021-04-01 12:00:00'
SECOND = '2021-04-02 12:00:00'
THIRD = '2021-04-03 12:00:00'
FOURTH = '2021-04-04 12:00:00'


def expect(db, query, rows, params=()):
    actual = db.execute(query, params).fetchall()
    assert actual == rows, (query, actual, rows)


def fts(db, token, *ids):
    expect(db, 'SELECT rowid FROM messages_fts WHERE messages_fts MATCH ? ORDER BY rowid',
           [(i,) for i in ids], (token,))


def seed_v2(path):
    create(path, 2)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executemany('INSERT INTO sessions(id,provider,model,created_at,updated_at) VALUES (?, ?, ?, ?, ?)', [
            ('mixed', 'Fixture display', 'synthetic-model', THIRD, FOURTH),
            ('sparse', 'Fixture display', 'synthetic-model', FIRST, FOURTH),
            ('empty', 'Fixture display', 'synthetic-model', SECOND, FOURTH),
        ])
        db.execute("""UPDATE sessions SET name='Synthetic résumé', search=1,
                    tools='["read_file"]', mcp='[]', tags='["offline"]',
                    user_turns=7,llm_turns=9,tool_calls=5,input_tokens=123,output_tokens=45,
                    status='completed' WHERE id='mixed'""")
        # Duplicate sequence 11 in one session. ID breaks the same-time tie;
        # the nonduplicate sequence 99 also moves, but only in that session.
        add_message(db, 30, 'mixed', 'assistant', 'zephyr response', SECOND, 11)
        add_message(db, 42, 'mixed', 'tool', 'garnet tool output', FOURTH, 99)
        add_message(db, 33, 'mixed', 'assistant', 'agate followup', THIRD, 77)
        add_message(db, 19, 'mixed', 'user', 'quartz question', SECOND, 11)
        add_message(db, 55, 'sparse', 'system', 'umber background', THIRD, 4)
        add_message(db, 58, 'sparse', 'assistant', 'zephyr answer', FIRST, 9)
        db.execute('UPDATE messages SET duration_ms=317 WHERE id=30')
        fts(db, 'zephyr', 30, 58)


def verify_v2(db):
    expect(db, '''SELECT id, number, last_user_message_at, last_message_at, message_count
                  FROM sessions ORDER BY number''', [
        ('sparse', 1, None, FIRST, 1),
        ('empty', 2, None, None, 0),
        ('mixed', 3, SECOND, THIRD, 3),
    ])
    expect(db, '''SELECT id, session_id, sequence, role, text_content, duration_ms
                  FROM messages ORDER BY session_id, sequence''', [
        (19, 'mixed', 0, 'user', 'quartz question', None),
        (30, 'mixed', 1, 'assistant', 'zephyr response', 317),
        (33, 'mixed', 2, 'assistant', 'agate followup', None),
        (42, 'mixed', 3, 'tool', 'garnet tool output', None),
        (55, 'sparse', 4, 'system', 'umber background', None),
        (58, 'sparse', 9, 'assistant', 'zephyr answer', None),
    ])
    expect(db, '''SELECT name, provider, model, search, tools, mcp, tags, user_turns, llm_turns,
                         tool_calls, input_tokens, output_tokens, status, mode, origin
                  FROM sessions WHERE id='mixed' ''', [
        ('Synthetic résumé', 'Fixture display', 'synthetic-model', 1, '["read_file"]', '[]',
         '["offline"]', 7, 9, 5, 123, 45, 'completed', 'chat', 'tui'),
    ])
    fts(db, 'zephyr', 30, 58)
    fts(db, 'quartz', 19)
    # Raw external-content FTS retains even tool rows; visible search filters
    # those separately. The rebuilt FTS rowids must still point to the same rows.
    fts(db, 'garnet', 42)


def seed_v26(path):
    create(path, 26)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executemany('''INSERT INTO sessions(id,provider,model,number,created_at,updated_at,
                           pinned,last_user_message_at,last_message_at)
                           VALUES (?, 'Fixture display', 'synthetic-model', ?,?,?, ?,?,?)''', [
            ('transcript', 51, FIRST, FOURTH, 1, FIRST, THIRD),
            ('pinned-tie', 65, FIRST, SECOND, 1, None, THIRD),
            ('pinned-older', 80, FIRST, FOURTH, 1, SECOND, None),
            ('unpinned', 90, SECOND, FOURTH, 0, FOURTH, FOURTH),
        ])
        for seq, (role, content, tail) in enumerate([
            ('user', 'alder prompt', 0),
            ('assistant', 'larch response', 0),
            ('assistant', '\t\n\v\f\r ', 0),  # assistant turns without display text are not bubbles
            ('user', '\t[Context Compaction] echomarker', 0),
            ('assistant', 'fir replay', 1),
            ('user', 'spruce replay', 1),
            ('user', None, 0),  # a user row without display text still counts
            ('event', 'cedar divider', 0),
            ('developer', 'willow instruction', 0),
            ('tool', 'birch result', 0),
        ]):
            add_message(db, 101 + seq, 'transcript', role, content, SECOND, seq, tail=tail)
        db.execute('UPDATE messages SET turn_index=4 WHERE id=102')
        db.executemany('INSERT INTO push_subscriptions VALUES (?, ?, ?, ?, ?, ?)', [
            ('sub-a', 'https://a.invalid', 'fixture-key-a', 'fixture-auth-a', FIRST, SECOND),
            ('sub-b', 'https://b.invalid', 'fixture-key-b', 'fixture-auth-b', THIRD, None),
        ])
        expect(db, "SELECT message_count FROM sessions WHERE id='transcript'", [(5,)])
        fts(db, 'larch', 102)


def verify_v26(db):
    expect(db, '''SELECT id, number, message_count, transcript_rev, pin_order, created_by
                  FROM sessions ORDER BY number''', [
        ('transcript', 51, 3, 3, 2, ''),
        ('pinned-tie', 65, 0, 0, 1, ''),
        ('pinned-older', 80, 0, 0, 3, ''),
        ('unpinned', 90, 0, 0, None, ''),
    ])
    expect(db, '''SELECT id,endpoint,status,created_at,updated_at,last_used_at,client_kind
                  FROM push_subscriptions ORDER BY id''', [
        ('sub-a', 'https://a.invalid', 'active', FIRST, FIRST, SECOND, 'browser'),
        ('sub-b', 'https://b.invalid', 'active', THIRD, THIRD, None, 'browser'),
    ])
    expect(db, '''SELECT id, compaction_tail, turn_index, author_id FROM messages
                  WHERE id BETWEEN 102 AND 106 ORDER BY id''', [
        (102, 0, 4, ''), (103, 0, 0, ''), (104, 0, 0, ''), (105, 1, 0, ''), (106, 1, 0, ''),
    ])
    fts(db, 'echomarker', 104)
    fts(db, 'larch', 102)
    fts(db, 'fir', 105)
    fts(db, 'cedar', 108)
    # Exercise triggers on the migrated copy, not just the existence of their names.
    db.execute('SAVEPOINT b8a_trigger_probe')
    db.execute("UPDATE messages SET text_content='maple visible' WHERE id=103")
    expect(db, "SELECT message_count FROM sessions WHERE id='transcript'", [(4,)])
    fts(db, 'maple', 103)
    db.execute("UPDATE messages SET text_content='walnut edit', compaction_tail=1 WHERE id=102")
    expect(db, "SELECT message_count FROM sessions WHERE id='transcript'", [(3,)])
    fts(db, 'larch')
    fts(db, 'walnut', 102)
    db.execute('DELETE FROM messages WHERE id=103')
    expect(db, "SELECT message_count FROM sessions WHERE id='transcript'", [(2,)])
    fts(db, 'maple')
    db.execute("""INSERT INTO messages(session_id, role, parts, text_content, sequence, author_id)
                  VALUES ('unpinned', 'user', '[]', 'hazel first', 0, 'synthetic-author')""")
    expect(db, "SELECT message_count, created_by FROM sessions WHERE id='unpinned'", [(1, 'synthetic-author')])
    db.execute('ROLLBACK TO b8a_trigger_probe')
    db.execute('RELEASE b8a_trigger_probe')


def main(executable):
    executable = Path(executable)
    assert executable.is_absolute() and executable.is_file(), 'provide the absolute standalone executable path'
    with tempfile.TemporaryDirectory(prefix='b8a-', dir='/tmp') as tmp:
        root = Path(tmp)
        bin_dir, home, work = (root / name for name in ('bin', 'home', 'work'))
        for path in (bin_dir, home, work):
            path.mkdir(mode=0o700)
        binary = bin_dir / 'term-llm'
        shutil.copyfile(executable, binary)
        binary.chmod(0o700)
        # Nothing else is installed beside the candidate or on its PATH. Do
        # not inherit helper overrides, authentication, or real XDG paths.
        env = dict(PATH=str(bin_dir), HOME=str(home), TMPDIR=tmp, LC_ALL='C', TZ='UTC',
                   XDG_CONFIG_HOME=str(home / 'config'), XDG_DATA_HOME=str(home / 'data'),
                   XDG_STATE_HOME=str(home / 'state'), XDG_CACHE_HOME=str(home / 'cache'),
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        assert os.listdir(bin_dir) == ['term-llm']

        def run(action, *paths):
            return subprocess.run([binary, 'db', action, 'sessions', *paths], cwd=work, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)

        for version, seed, verify in ((2, seed_v2, verify_v2), (26, seed_v26, verify_v26)):
            source, output = (work / f'v{version}-{name}.sqlite' for name in ('source', 'result'))
            seed(source)
            before = source.read_bytes()
            done = run('migrate', source, output)
            assert done.returncode == 0, (version, done.stdout, done.stderr)
            check = run('check', output)
            assert check.returncode == 0, (version, check.stdout, check.stderr)
            assert source.read_bytes() == before
            assert stat.S_IMODE(output.stat().st_mode) == 0o600
            for base in (source, output):
                for suffix in ('-wal', '-shm', '-journal'):
                    assert not base.with_name(base.name + suffix).exists(), (base.name, suffix)
            with closing(sqlite3.connect(output)) as db:
                db.execute('PRAGMA foreign_keys=ON')
                expect(db, 'SELECT id,version FROM schema_version', [(1, 87)])
                expect(db, 'PRAGMA integrity_check', [('ok',)])
                expect(db, 'PRAGMA foreign_key_check', [])
                verify(db)
    print('PASS: v2/v26 rows, sequence, activity, counts, metadata, pin order and FTS without Go')


if __name__ == '__main__':
    main(sys.argv[1])
