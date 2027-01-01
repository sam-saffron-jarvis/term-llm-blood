"""A stalled upstream stream commits a terminal error pair before disconnecting."""
import http.client
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


with Proxy(sys.argv[1], flags=['--request-timeout', '1s']) as p:
    token = p.issue()['token']
    p.gate.clear()
    path = '/local/chat/completions'
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        def pairs():
            rows = db.execute('''
                SELECT r.id, r.outcome, r.data, m.data FROM requests r
                LEFT JOIN money_history m ON r.id = m.request_id ORDER BY r.seq
            ''').fetchall()
            results = []
            for request_id, outcome, raw_request, raw_money in rows:
                assert raw_money is not None, 'missing paired money row'
                record, entry = json.loads(raw_request), json.loads(raw_money)
                assert record['id'] == request_id and record['outcome'] == outcome
                assert entry['Money'] == record['money']
                assert entry['DeviceID'] == record['caller_id']
                assert record['money']['kind'] == 'unspecified'
                results.append((outcome, record['status']))
            return results

        with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as c:
            c.request('POST', path, '{"stream":true}', {
                'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
            })
            r = c.getresponse()
            assert r.status == 200 and r.readline() == b'data: hello\n'
            try:
                r.read()
            except http.client.IncompleteRead as err:
                assert b'[DONE]' not in err.partial
            else:
                raise AssertionError('stalled stream ended without a truncation error')
            assert pairs() == [('error', 504)]

        assert p.api('GET', '/healthz', token='')[0] == 200
        assert p.api('GET', '/local/models', token=token) == (200, {'data': [{'id': 'tiny'}]})
        assert pairs() == [('error', 504), ('complete', 200)]
        assert [(method, path) for method, path, _, _ in p.seen] == [
            ('POST', '/v1/chat/completions'), ('GET', '/v1/models'),
        ]

print('OK: idle timeout persists its final pair and subsequent requests succeed')
