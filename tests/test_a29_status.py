"""Read live admin state while four shards serve traffic that writes the ledger."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
from threading import Barrier
import time

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '4'
    writers, readers, rounds = 4, 4, 8
    total = writers * rounds
    start = Barrier(writers + readers, timeout=10)

    def totals():
        status, state = p.api('GET', '/_proxy/api/state')
        assert status == 200 and isinstance(state, dict), ('state HTTP', status)
        counts = state['totals']
        assert all(type(counts[k]) is int for k in ('requests', 'complete', 'errors'))
        assert 0 <= counts['complete'] <= counts['requests'] <= total, counts
        assert counts['errors'] == 0, counts
        return counts['requests'], counts['complete']

    with p:
        caller = p.issue('status-load')

        def worker(i):
            for n in range(rounds):
                start.wait()
                if i < writers:
                    body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': f'{i}:{n}'}]}
                    status, reply = p.api('POST', '/local/chat/completions', body, token=caller['token'])
                    assert status == 200 and reply == {'echo': body}, ('proxied HTTP', status)
                else:
                    totals()
                    totals()

        with ThreadPoolExecutor(max_workers=writers + readers) as pool:
            list(pool.map(worker, range(writers + readers)))
        deadline = time.monotonic() + 10
        while (actual := totals()) != (total, total):
            assert time.monotonic() < deadline, ('eventual totals', actual)
            time.sleep(.025)
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('SELECT r.id,r.outcome,r.data,m.data FROM requests r '
                              'LEFT JOIN money_history m ON m.request_id=r.id').fetchall()
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (total,)
        assert len(rows) == len({rid for rid, *_ in rows}) == total
        for rid, outcome, record, history in rows:
            assert outcome == 'complete' and history is not None, 'missing terminal pair'
            meta, money = json.loads(record), json.loads(history)
            assert meta['id'] == rid and meta['outcome'] == outcome and meta['status'] == 200
            assert meta['caller_id'] == money['DeviceID'] == caller['caller']['id']
            assert meta['money'] == money['Money']
        p.proc.terminate()
        log, _ = p.proc.communicate(timeout=8)
        assert p.proc.returncode == 0, p.proc.returncode
        for error in (b'is locked', b'database is busy', b'sqlite_busy', b'sqlite_locked'):
            assert error not in log.lower(), 'proxy logged a lock error'


if __name__ == '__main__':
    main(sys.argv[1])
