"""Four gated SSE calls stay pending while eight short calls commit distinct pairs."""
import http.client
import json
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from threading import Event

from proxy_fixture import Proxy


class ManualGate(Event):
    def wait(self, timeout=None):
        # Do not let the fixture's automatic release race the assertions.
        return super().wait()


with Proxy(sys.argv[1]) as p, ExitStack() as stack:
    p.gate = ManualGate()
    stack.callback(p.gate.set)
    callers = [p.issue(f'mixed-{i}') for i in range(12)]
    ids = [user['caller']['id'] for user in callers]
    path = '/local/chat/completions'
    dbfile = p.root / 'state/blood-proxy.sqlite3'
    db = stack.enter_context(closing(sqlite3.connect(dbfile.as_uri() + '?mode=ro', uri=True)))

    def history(complete):
        rows = db.execute('SELECT r.id,r.seq,r.outcome,r.data,m.data FROM requests r '
                          'JOIN money_history m ON r.id=m.request_id').fetchall()
        assert len(rows) == len({r[0] for r in rows}) == len({r[1] for r in rows}) == 12
        for table in ('requests', 'money_history'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (12,)
        pairs = {}
        for request_id, seq, outcome, raw, ledger in rows:
            req, money = json.loads(raw), json.loads(ledger)
            caller = req['caller_id']
            assert caller not in pairs and req['id'] == request_id
            assert req['money'] == money['Money'] and money['DeviceID'] == caller
            assert outcome == req['outcome'] == ('complete' if caller in complete else 'unknown')
            assert req['money']['kind'] != 'unmeasured' if caller in complete else req['money']['kind'] == 'unmeasured'
            if caller in complete:
                assert req['status'] == 200
            pairs[caller] = (request_id, seq)
        assert pairs.keys() == set(ids)
        return pairs

    streams = []
    for i in range(4):
        conn = stack.enter_context(closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)))
        conn.request('POST', path, json.dumps({'stream': True, 'marker': i}),
                     {'Authorization': 'Bearer ' + callers[i]['token'], 'Content-Type': 'application/json'})
        response = conn.getresponse()
        assert response.status == 200 and response.readline() == b'data: hello\n'
        streams.append(response)

    def short(i):
        body = {'marker': i}
        assert p.api('POST', path, body, token=callers[i]['token']) == (200, {'echo': body})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(short, range(4, 12)))
    pending = history(set(ids[4:]))
    p.gate.set()
    assert all(r.read() == b'\ndata: [DONE]\n\n' for r in streams)
    assert history(set(ids)) == pending
    assert Counter(json.loads(raw)['marker'] for _, _, _, raw in p.seen) == Counter(range(12))
