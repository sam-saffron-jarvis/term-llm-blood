"""Repeated bursts of fresh GET connections preserve every request/history pair."""
import json
import sqlite3
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from proxy_fixture import Proxy


def check(binary):
    width, batches = 12, 10
    total = width * batches
    with Proxy(binary) as p:
        # Keep the fixture's accept backlog from limiting the proxy burst.
        p.up.socket.listen(32)
        clients = [p.issue(name=f'churn-{i}') for i in range(width)]
        expected = Counter({client['caller']['id']: batches for client in clients})
        start = Barrier(width, timeout=5)

        def get(client):
            start.wait()
            # Proxy.api opens and closes a fresh connection on every call.
            status, body = p.api('GET', '/local/models', token=client['token'])
            assert status == 200, status
            assert body == {'data': [{'id': 'tiny'}]}, 'unexpected GET response'

        with ThreadPoolExecutor(max_workers=width) as pool:
            for _ in range(batches):
                list(pool.map(get, clients, timeout=15))

        assert Counter((method, path) for method, path, _, _ in p.seen) == {
            ('GET', '/v1/models'): total,
        }, 'unexpected upstream request count or target'

        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        deadline = time.monotonic() + 5
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            while True:
                rows = db.execute('''
                    SELECT r.id, r.caller, r.route, r.method, r.path, r.outcome,
                           r.data, m.caller, m.route, m.data
                    FROM requests r LEFT JOIN money_history m ON m.request_id = r.id
                ''').fetchall()
                if len(rows) == total and all(row[5] == 'complete' for row in rows):
                    break
                assert time.monotonic() < deadline, ('terminal pairs', len(rows))
                time.sleep(0.02)
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (total,)

        assert len({row[0] for row in rows}) == total
        assert Counter(row[1] for row in rows) == expected, 'request dropped or misattributed'
        for rid, caller, route, method, path, outcome, req, money_caller, money_route, money in rows:
            assert rid and (route, method, path.lstrip('/')) == ('local', 'GET', 'models')
            assert (money_caller, money_route) == (caller, route), 'missing or mismatched pair'
            record, entry = json.loads(req), json.loads(money)
            assert (record['status'], record['outcome']) == (200, outcome)
            assert entry['DeviceID'] == caller and entry['Money'] == record['money']


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: 120 fresh GET connections completed with matching request/history pairs')
