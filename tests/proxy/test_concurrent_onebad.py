"""One caller's audit insert failure must not lose or replay concurrent good calls."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
from threading import Barrier

from proxy_fixture import Proxy


def main(binary):
    jobs = [(caller, f'{caller}-{i}') for i in range(6) for caller in ('good', 'bad')]
    expected = Counter(marker for caller, marker in jobs if caller == 'good')
    start = Barrier(len(jobs))
    with Proxy(binary, flags=['--max-concurrent', '32']) as p:
        callers = {name: p.issue(name) for name in ('good', 'bad')}
        good_id = callers['good']['caller']['id']
        bad_id = callers['bad']['caller']['id']
        with closing(sqlite3.connect(p.root / 'state/blood-proxy.sqlite3')) as db:
            quoted_bad, = db.execute('SELECT quote(?)', (bad_id,)).fetchone()
            db.execute(f'''CREATE TRIGGER reject_one_caller BEFORE INSERT ON requests
                           WHEN NEW.caller = {quoted_bad}
                           BEGIN SELECT RAISE(ABORT, 'synthetic insert failure'); END''')
            db.commit()

            def call(job):
                caller, marker = job
                start.wait(timeout=15)
                return p.api('POST', '/local/chat/completions', {'model': marker},
                             token=callers[caller]['token'])

            with ThreadPoolExecutor(max_workers=len(jobs)) as workers:
                replies = list(workers.map(call, jobs))

            for (caller, marker), (status, body) in zip(jobs, replies):
                if caller == 'bad':
                    assert status == 503, (marker, status)
                else:
                    assert status == 200, (marker, status)
                    assert body['echo']['model'] == marker, marker
            assert Counter(json.loads(raw)['model'] for _, _, _, raw in p.seen) == expected

            for table in ('requests', 'money_history'):
                assert db.execute(f'SELECT caller FROM {table}').fetchall() == [
                    (good_id,)] * len(expected), table
            pairs = db.execute('''SELECT r.id, r.outcome, r.data, m.data
                                  FROM requests r JOIN money_history m ON r.id = m.request_id''').fetchall()
            assert len(pairs) == len(expected)
            for request_id, outcome, raw_request, raw_money in pairs:
                request, money = json.loads(raw_request), json.loads(raw_money)
                assert request['id'] == request_id
                assert outcome == request['outcome'] == 'complete' and request['status'] == 200
                assert request['caller_id'] == money['DeviceID'] == good_id
                assert request['money'] == money['Money']
    print('OK: one caller rejected; every good call forwarded once and paired')


if __name__ == '__main__':
    main(sys.argv[1])
