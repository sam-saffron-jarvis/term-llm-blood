"""Reverse completion order must not change history order or split ledger pairs."""
import http.client
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from proxy_fixture import Proxy


class ManualGate(Event):
    def wait(self, timeout=None):
        return super().wait()  # Only the test releases the fixture's SSE.


def check(binary, sharded):
    p = Proxy(binary)
    if sharded:
        p.env['TERM_PROXY_SHARDS'] = '4'
    p.gate, arrived, release = ManualGate(), Event(), Event()

    class Up(p.up.RequestHandlerClass):
        def do_GET(self):
            arrived.set()
            if release.wait(10):
                super().do_GET()

    p.up.RequestHandlerClass = Up
    path = '/local/chat/completions'
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    with p, ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(uri, uri=True)) as db, \
            closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as stream:
        callers = [p.issue(name) for name in ('held', 'first-fast', 'second-fast')]
        ids = [c['caller']['id'] for c in callers]

        def pairs(outcomes):
            rows = db.execute('SELECT r.seq,r.id,r.outcome,r.data,m.data FROM requests r '
                              'LEFT JOIN money_history m ON r.id=m.request_id ORDER BY r.seq').fetchall()
            assert len(rows) == len({r[0] for r in rows}) == len({r[1] for r in rows}) == 3
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (3,)
            for (_, rid, outcome, raw, ledger), caller, expected in zip(rows, ids, outcomes):
                assert ledger is not None
                req, money = json.loads(raw), json.loads(ledger)
                assert (req['id'], req['caller_id'], money['DeviceID']) == (rid, caller, caller)
                assert req['outcome'] == outcome == expected and req['money'] == money['Money']
            return [(seq, rid) for seq, rid, *_ in rows]

        try:
            stream.request('POST', path, '{"stream":true}', {'Content-Type': 'application/json',
                           'Authorization': 'Bearer ' + callers[0]['token']})
            response = stream.getresponse()
            assert response.status == 200 and response.readline() == b'data: hello\n'
            first = pool.submit(p.api, 'GET', '/local/models', token=callers[1]['token'])
            assert arrived.wait(5), 'first fast call never reached upstream'
            body = {'model': 'tiny'}
            assert p.api('POST', path, body, token=callers[2]['token']) == (200, {'echo': body})
            before = pairs(('unknown', 'unknown', 'complete'))
            release.set()
            assert first.result(timeout=5) == (200, {'data': [{'id': 'tiny'}]})
            assert pairs(('unknown', 'complete', 'complete')) == before
        finally:
            release.set()
            p.gate.set()
        assert response.read() == b'\ndata: [DONE]\n\n'
        assert pairs(('complete',) * 3) == before
        status, history = p.api('GET', '/_proxy/api/requests')
        assert status == 200 and [(r['seq'], r['id']) for r in history['requests']] == before[::-1]
for sharded in (True, False):
    check(sys.argv[1], sharded)
