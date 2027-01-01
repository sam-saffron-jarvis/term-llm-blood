"""Portable oldest, v0, v86 and v87 session copy/open/export journeys, CLI only."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from session_schema_fixture import (
    FINISH, HIGH_WATER, MESSAGES, NAME, QUEST, REPLY, SESSION_ID, START, SUMMARY,
    IsolatedCLI, isolated_root, seed, snapshot, text_parts,
)


def hits(db, query):
    return db.execute('SELECT rowid FROM messages_fts WHERE messages_fts MATCH ? ORDER BY rowid',
                      (query,)).fetchall()


def verify_db(dest, version):
    early = version in (None, 0)
    number = 1 if early else 42
    high = 29 if early else HIGH_WATER
    with closing(sqlite3.connect(dest.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        assert db.execute('SELECT id,version FROM schema_version').fetchall() == [(1, 87)]
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert db.execute('SELECT id,number,name,summary,provider,model,message_count,created_at,updated_at '
                          'FROM sessions').fetchall() == [
                              (SESSION_ID, number, NAME, SUMMARY, 'fixture', 'tiny', 2, START, FINISH)]
        rows = db.execute('SELECT id,role,parts,text_content,duration_ms,created_at,sequence '
                          'FROM messages ORDER BY sequence').fetchall()
        assert rows == [(mid, role, text_parts(text), text, ms, stamp, seq)
                        for mid, role, text, ms, stamp, seq in MESSAGES], rows
        assert db.execute("SELECT seq FROM sqlite_sequence WHERE name='messages'").fetchall() == [(high,)]
        assert db.execute('SELECT session_id,last_reserved FROM session_spill_counters').fetchall() == (
            [(SESSION_ID, 6)] if version == 87 else [])
        assert hits(db, 'quinces') == [(29,)] and hits(db, 'mulberries') == [(7,)]
        assert not hits(db, 'discardcanary')
    return number, high


def verify_write(dest, high):
    """Probe actual migrated FTS triggers and continued identity allocation, then roll back."""
    with closing(sqlite3.connect(dest)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN')
        new_id = db.execute('INSERT INTO messages(session_id,role,parts,text_content,sequence) '
                            "VALUES(?,'assistant','[]','insertcanary',2)", (SESSION_ID,)).lastrowid
        assert new_id == high + 1
        assert hits(db, 'insertcanary') == [(new_id,)]
        db.execute("UPDATE messages SET text_content='updatecanary' WHERE id=?", (new_id,))
        assert hits(db, 'updatecanary') == [(new_id,)] and not hits(db, 'insertcanary')
        db.execute('DELETE FROM messages WHERE id=?', (new_id,))
        assert not hits(db, 'updatecanary')
        # rank=1 compares the complete external-content index against messages.
        db.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('integrity-check',1)")
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        db.rollback()


def journey(binary):
    with isolated_root() as tmp:
        fx = IsolatedCLI(binary, Path(tmp))
        for version in (86, 87, None, 0):
            case = fx.root / ('versionless' if version is None else f'v{version}')
            source_dir, output_dir = case / 'source', case / 'output'
            source_dir.mkdir(mode=0o700, parents=True)
            output_dir.mkdir(mode=0o700)
            source, dest = source_dir / 'old.db', output_dir / 'copy.db'
            if version in (86, 87):
                assert fx.run('db', 'init', 'sessions', source).strip() == 'sessions schema v87 OK'
            seed(source, version, fx.cwd)
            before = snapshot(source)
            assert before[-1] == ['old.db']
            assert fx.run('db', 'migrate', 'sessions', source, dest).strip() == 'sessions schema v87 OK'
            assert dest.stat().st_mode & 0o777 == 0o600 and dest.stat().st_nlink == 1
            assert (dest.stat().st_dev, dest.stat().st_ino) != before[:2]
            number, high = verify_db(dest, version)

            migrated = snapshot(dest)
            assert migrated[-1] == ['copy.db']
            assert fx.run('db', 'check', 'sessions', dest).strip() == 'sessions schema v87 OK'
            args = ('--session-db', dest, 'sessions')
            listing = fx.run(*args, 'list')
            assert f'#{number} {SESSION_ID} ' in listing and NAME in listing, listing
            shown = json.loads(fx.run(*args, 'show', '--json', f'#{number}'))
            assert (shown['session']['id'], shown['session']['name'], shown['session']['number'],
                    shown['session']['user_turns']) == (SESSION_ID, NAME, number, 1), shown
            assert [(msg['role'], msg['text_content'], msg['sequence']) for msg in shown['messages']] == [
                ('user', QUEST, 0), ('assistant', REPLY, 1)], shown
            out = case / 'transcript.md'
            fx.run(*args, 'export', SESSION_ID, out)
            transcript = out.read_text(encoding='utf-8')
            assert QUEST in transcript and REPLY in transcript
            assert transcript.index(QUEST) < transcript.index(REPLY)
            assert snapshot(dest) == migrated

            verify_write(dest, high)
            assert snapshot(dest) == migrated
            assert snapshot(source) == before
            print(f'PASS {case.name}: source unchanged; v87 copy, FTS, sequence, list/show/export', flush=True)


if __name__ == '__main__':
    journey(sys.argv[1])
