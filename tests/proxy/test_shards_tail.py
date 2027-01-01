"""Short forwards keep succeeding while an idle stream times out on a four-shard proxy."""
import http.client
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing

from proxy_fixture import Proxy

p = Proxy(sys.argv[1], flags=['--request-timeout', '3s'])
p.env['TERM_PROXY_SHARDS'] = '4'
with p:
    token = p.issue()['token']
    p.gate.clear()

    class Upstream(p.up.RequestHandlerClass):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(b'data: hello\n\n')
            self.wfile.flush()
            p.gate.wait(20)

    p.up.RequestHandlerClass = Upstream
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    short = ('GET', 'models', 'complete', 200)
    stalled = ('POST', 'chat/completions', 'error', 504)

    def audit():
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('''SELECT r.id,r.outcome,r.data,m.data FROM requests r
                                 LEFT JOIN money_history m ON m.request_id=r.id''').fetchall()
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (len(rows),)
        assert len({request_id for request_id, *_ in rows}) == len(rows)
        results = Counter()
        for request_id, outcome, raw, history in rows:
            assert history is not None, 'missing paired money row'
            record, entry = json.loads(raw), json.loads(history)
            assert record['id'] == request_id and record['outcome'] == outcome
            assert entry['Money'] == record['money']
            assert entry['DeviceID'] == record['caller_id']
            if outcome == 'unknown':
                assert record['method']=='POST' and entry['Money']['kind']=='unmeasured'
                continue
            results[(record['method'], record['path'].lstrip('/'), outcome, record['status'])] += 1
        return results

    def query():
        assert p.api('GET', '/local/models', token=token) == (200, {'data': [{'id': 'tiny'}]})

    with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=10)) as conn:
        conn.request('POST', '/local/chat/completions', '{"stream":true}', {
            'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
        })
        with closing(conn.getresponse()) as response:
            assert response.status == 200 and response.readline() == b'data: hello\n'
            for _ in range(8):
                query()
            assert audit() == Counter({short: 8}), 'short queries did not finish while stream was pending'
            try:
                response.read()
            except http.client.IncompleteRead:
                pass
            else:
                raise AssertionError('idle stream did not end with a truncated response')
            assert audit() == Counter({short: 8, stalled: 1})
    query()
    assert audit() == Counter({short: 9, stalled: 1})
