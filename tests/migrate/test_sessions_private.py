"""The native Go-history dispatcher must not capture older Blood formats."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from session_schema_fixture import IsolatedCLI, isolated_root
from test_inspect_legacy import PRIVATE_ID, QUESTION, REPLY, seed_private


def seed_web(path):
    path.touch(mode=0o600, exist_ok=False)
    base = dict(id='chat', number=7, title='Synthetic chat', provider='fixture', model='tiny',
                created=1700000000000, updated=1700000000400)
    turn = dict(client='client', response='reply', user='anise question', answer='mint answer', at=base['updated'])
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript('''CREATE TABLE admitted(client TEXT PRIMARY KEY);
            CREATE TABLE chats(id TEXT PRIMARY KEY,n INTEGER UNIQUE,summary TEXT,history TEXT,updated INTEGER);
            INSERT INTO admitted VALUES('client');''')
        db.execute('INSERT INTO chats VALUES(?,?,?,?,?)', (
            base['id'], base['number'], json.dumps(dict(base, count=1, last='reply')),
            json.dumps(dict(base, turns=[turn])), base['updated']))


def check(binary):
    with isolated_root() as tmp:
        cli = IsolatedCLI(binary, Path(tmp))
        for version in (1, 2, 'web'):
            source = cli.root / f'private-{version}.db'
            dest = source.with_suffix('.new')
            if version == 'web':
                seed_web(source)
            else:
                seed_private(source, version)
            before = source.read_bytes()
            cli.run('db', 'migrate', 'sessions', source, dest)
            assert source.read_bytes() == before
            cli.run('db', 'check', 'sessions', dest)
            with closing(sqlite3.connect(dest.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                assert db.execute('SELECT version FROM schema_version').fetchall() == [(87,)]
                row = db.execute('SELECT id,number,name,origin FROM sessions').fetchall()
                messages = db.execute('SELECT text_content FROM messages ORDER BY sequence').fetchall()
                if version == 'web':
                    assert row == [('chat', 7, 'Synthetic chat', 'web')]
                    assert messages == [('anise question',), ('mint answer',)]
                    assert db.execute("SELECT value FROM metadata WHERE key='blood.web.admit.client'").fetchall() == [('1',)]
                else:
                    assert row == [(PRIVATE_ID, 1, '' if version == 1 else 'Named private control', 'tui')]
                    assert len(messages) == 4 and messages[0] == (QUESTION,) and messages[-1] == (REPLY,)
                assert db.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'question'").fetchone()[0] > 0
    print('PASS private Blood v1/v2 and Web session conversions')


if __name__ == '__main__':
    check(sys.argv[1])
