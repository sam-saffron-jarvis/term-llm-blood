"""Exercise proxy v16-to-v17 startup migration with disposable loopback state."""

import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def check(binary):
    route = '/local/models'
    expected = (200, {'data': [{'id': 'tiny'}]})
    with Proxy(binary) as p:
        token = p.issue(name='upgrade-caller')['token']
        assert p.api('GET', route, token=token) == expected
        p.stop()

        path = p.root / 'state/blood-proxy.sqlite3'
        with closing(sqlite3.connect(f'{path.as_uri()}?mode=rw', uri=True)) as db:
            assert db.execute('PRAGMA user_version').fetchone() == (17,)
            # The pinned Go v17 migration adds this table (and its implicit PK).
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('DROP TABLE spend_rollup')
                db.execute('PRAGMA user_version = 16')

        p.start()
        assert p.api('GET', route, token=token) == expected
        p.stop()

        with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as db:
            assert db.execute('PRAGMA user_version').fetchone() == (17,)
            assert db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='spend_rollup'"
            ).fetchone() == (1,)


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: proxy upgrades v16 to v17 and preserves caller access')
