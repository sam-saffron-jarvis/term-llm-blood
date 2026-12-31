"""Close a caller with admission blocked by a separate SQLite writer."""
import http.client
import json
import select
import sqlite3
import sys
import time
from contextlib import ExitStack, closing

from proxy_fixture import Proxy


with Proxy(sys.argv[1], flags=['--max-concurrent=1']) as p:
    token = p.issue()['token']
    path = '/local/chat/completions'
    db_path = p.root / 'state/blood-proxy.sqlite3'
    with closing(sqlite3.connect(db_path)) as lock:
        lock.execute('BEGIN IMMEDIATE')
        try:
            with ExitStack() as clients:
                pending = {}
                # Whichever request gets the slot, the other observes it occupied.
                for _ in range(2):
                    c = clients.enter_context(closing(http.client.HTTPConnection(
                        '127.0.0.1', p.port, timeout=5)))
                    c.request('POST', path, '{"model":"abandoned"}', {
                        'Authorization': 'Bearer ' + token,
                        'Content-Type': 'application/json',
                    })
                    pending[c.sock] = c
                ready, _, _ = select.select(list(pending), [], [], 5)
                assert len(ready) == 1, 'expected one rejected caller and one waiting for SQLite'
                with closing(pending[ready[0]].getresponse()) as rejected:
                    assert rejected.status == 503, rejected.status
            # Both caller sockets are closed before the lock is released.
            assert p.api('GET', '/healthz', token='')[0] == 200
        finally:
            lock.rollback()

    deadline = time.monotonic() + 5
    while True:
        status, reply = p.api('POST', path, {'model': 'recovery'}, token=token)
        if status != 503 or time.monotonic() >= deadline:
            break
        time.sleep(0.025)
    assert status == 200 and reply == {'echo': {'model': 'recovery'}}, status

    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')  # Compare both tables in one WAL snapshot.
        rows = db.execute('SELECT r.outcome,r.data,m.data FROM requests r '
                          'LEFT JOIN money_history m ON m.request_id=r.id ORDER BY r.seq').fetchall()
        assert 1 <= len(rows) <= 2 and rows[-1][0] == 'complete'
        assert db.execute('SELECT count(*) FROM money_history').fetchone() == (len(rows),)
        for _, record, money in rows:
            assert money is not None, 'request is missing its money pair'
            meta, entry = json.loads(record), json.loads(money)
            assert meta['money'] == entry['Money'] and meta['caller_id'] == entry['DeviceID']

    models = [json.loads(raw)['model'] for _, _, _, raw in p.seen]
    assert models.count('recovery') == 1 and models.count('abandoned') == 0, models
print('OK: caller disconnect during blocked admission preserves health, capacity, and audit pairs')
