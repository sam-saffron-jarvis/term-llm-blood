"""A clean restart preserves terminal audit pairs and appends without reusing IDs."""

import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def snapshot(proxy, expected):
    db_path = proxy.root / 'state/blood-proxy.sqlite3'
    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        rows = db.execute('''
            SELECT r.seq, r.id, r.outcome, r.data, m.data
            FROM requests r LEFT JOIN money_history m ON m.request_id = r.id
            ORDER BY r.seq
        ''').fetchall()
        money_count, = db.execute('SELECT COUNT(*) FROM money_history').fetchone()
    assert len(rows) == money_count == expected, (len(rows), money_count, expected)
    ids = {row[1] for row in rows}
    assert '' not in ids and len(ids) == expected, 'missing or reused request ID'
    for seq, _, outcome, record, money in rows:
        assert outcome == 'complete' and money is not None, (seq, outcome)
        meta, entry = json.loads(record), json.loads(money)
        assert meta['money'] == entry['Money'], (seq, 'money mismatch')
        assert meta['caller_id'] == entry['DeviceID'], (seq, 'caller mismatch')
    return rows


def request(proxy, token, marker):
    body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': marker}]}
    status, reply = proxy.api('POST', '/local/chat/completions', body, token=token)
    assert status == 200, status
    assert reply == {'echo': body}, 'unexpected upstream echo'


def main(binary):
    with Proxy(binary) as proxy:
        token = proxy.issue()['token']
        for marker in ('before-one', 'before-two', 'before-three'):
            request(proxy, token, marker)
        before = snapshot(proxy, 3)

        proc = proxy.proc
        proxy.stop()
        assert proc.returncode == 0, ('unclean shutdown', proc.returncode)
        proxy.start()  # Same config, state directory, upstream, and caller token.
        assert snapshot(proxy, 3) == before, 'restart changed existing pairs'
        assert len(proxy.seen) == 3, 'restart replayed upstream traffic'

        request(proxy, token, 'after-restart')
        after = snapshot(proxy, 4)
        assert after[:-1] == before, 'new request changed existing pairs'
        assert after[-1][0] > before[-1][0], 'request sequence did not advance'
        assert len(proxy.seen) == 4, 'expected exactly one new upstream request'


if __name__ == '__main__':
    main(sys.argv[1])
    print('OK: clean restart preserved audit pairs and appended a new request ID')
