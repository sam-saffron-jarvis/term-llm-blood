"""A failed terminal money update must leave both admission rows unchanged."""
import http.client
import json
import sqlite3
import sys
import time
from contextlib import closing

from proxy_fixture import Proxy

with Proxy(sys.argv[1]) as p:
    token = p.issue()['token']
    p.gate.clear()
    with closing(sqlite3.connect(p.root / 'state/blood-proxy.sqlite3')) as db:
        db.execute('''CREATE TRIGGER fail_terminal_money BEFORE UPDATE ON money_history
                      BEGIN SELECT RAISE(ABORT, 'synthetic terminal failure'); END''')
        db.commit()

        def snapshot():
            return db.execute('''SELECT r.outcome, r.data, m.data, r.seq, r.id
                                 FROM requests r LEFT JOIN money_history m ON m.request_id = r.id
                                 ORDER BY r.seq''').fetchall()

        with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as c:
            c.request('POST', '/local/chat/completions', '{"stream":true}',
                      {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            deadline = time.monotonic() + 5
            while not p.seen and time.monotonic() < deadline:
                time.sleep(.02)
            assert len(p.seen) == 1, 'request did not reach the upstream exactly once'
            pending = snapshot()
            (outcome, request_data, money_data, _, _), = pending
            assert outcome == 'unknown' and money_data is not None
            assert json.loads(request_data)['money'] == json.loads(money_data)['Money']

            p.gate.set()
            # Completion may produce a normal reply, an error, or a truncated stream.
            # Wait for the exchange to end, but do not assert HTTP success.
            try:
                c.getresponse().read()
            except (http.client.RemoteDisconnected, http.client.IncompleteRead, ConnectionResetError):
                pass

        assert p.api('GET', '/healthz', token='')[0] == 200
        assert snapshot() == pending, 'terminal failure changed the durable admission pair'
        assert len(p.seen) == 1, 'the proxy replayed the upstream request'

print('OK: terminal update failure left both rows unchanged without upstream replay')
