"""Sharded → native → sharded preserves the caller's scope and paired audit WAL."""

import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def snapshot(proxy, caller_id, count):
    path = proxy.root / 'state/blood-proxy.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        assert db.execute('PRAGMA journal_mode').fetchone() == ('wal',)
        rows = db.execute('''
            SELECT r.seq, r.id, r.caller, r.route, r.outcome, r.data, m.data
            FROM requests r LEFT JOIN money_history m
            ON m.request_id = r.id AND m.caller = r.caller AND m.route = r.route
            ORDER BY r.seq
        ''').fetchall()
        money_count, = db.execute('SELECT count(*) FROM money_history').fetchone()
    assert len(rows) == money_count == count
    assert all(row[1] for row in rows) and len({row[1] for row in rows}) == count
    for _, _, caller, route, outcome, record, money in rows:
        assert (caller, route, outcome) == (caller_id, 'local', 'complete')
        assert money is not None, 'missing paired money history'
        meta, entry = json.loads(record), json.loads(money)
        assert meta['caller_id'] == entry['DeviceID'] == caller_id
        assert meta['money'] == entry['Money']
    return rows


def exercise(proxy, token, marker):
    path = '/local/chat/completions'
    body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': marker}]}
    status, reply = proxy.api('POST', path, body, token=token)
    assert status == 200, status
    assert reply == {'echo': body}


def main(binary):
    p = Proxy(binary)
    p.env["TERM_PROXY_SHARDS"] = "1"
    with p:
        issued = p.issue('bridge', providers=['openai'])
        caller, token = issued['caller'], issued['token']
        assert caller['grants'] == ['local'] and not caller['revoked']
        discovery = p.discovery(token)
        assert [(x['id'], [(r['name'], r['local_prefix']) for r in x['routes']])
                for x in discovery['providers']] == [('openai', [('local', '/local/')])]
        before = []
        for count, mode in enumerate(('sharded', 'native', 'sharded-return'), 1):
            if count > 1:
                if mode == 'native':
                    del p.env["TERM_PROXY_SHARDS"]
                    p.env['TERM_PROXY_NATIVE'] = '1'
                else:
                    del p.env['TERM_PROXY_NATIVE']
                    p.env["TERM_PROXY_SHARDS"] = "1"
                p.start()
                assert snapshot(p, caller['id'], count - 1) == before
            assert p.state()['callers'] == [caller], 'caller or grants changed'
            assert p.discovery(token) == discovery, 'discovery scope changed'
            exercise(p, token, mode)
            p.stop()
            after = snapshot(p, caller['id'], count)
            assert after[:-1] == before and len(p.seen) == count
            before = after


if __name__ == '__main__':
    main(sys.argv[1])
