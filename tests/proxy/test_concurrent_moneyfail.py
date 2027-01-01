"""A failed money insert rolls back admission without contacting upstream."""
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    token = p.issue()['token']
    endpoint = '/local/chat/completions'

    def send(marker):
        return p.api('POST', endpoint, {'model': marker}, token=token)

    path = p.root / 'state/blood-proxy.sqlite3'
    with closing(sqlite3.connect(path, timeout=5)) as db:
        def snapshot():
            requests = db.execute('SELECT id, outcome, data FROM requests ORDER BY id').fetchall()
            money = db.execute('SELECT request_id, data FROM money_history ORDER BY request_id').fetchall()
            return requests, money

        assert send('baseline') == (200, {'echo': {'model': 'baseline'}})
        baseline = snapshot()
        assert tuple(map(len, baseline)) == (1, 1)
        assert len(p.seen) == 1

        with db:
            db.execute('''CREATE TRIGGER test_concurrent_moneyfail BEFORE INSERT ON money_history
                WHEN json_extract(NEW.data, '$.Money.kind') = 'unmeasured'
                BEGIN SELECT RAISE(ABORT, 'synthetic admission money failure'); END''')

        status, _ = send('blocked')
        assert status == 503, status
        assert snapshot() == baseline, 'failed admission changed requests or money history'
        assert len(p.seen) == 1, 'failed admission reached upstream'

        with db:
            db.execute('DROP TRIGGER test_concurrent_moneyfail')

        assert send('recovered') == (200, {'echo': {'model': 'recovered'}})
        requests, money = snapshot()
        assert tuple(map(len, (requests, money))) == (2, 2)
        assert baseline[0][0] in requests and baseline[1][0] in money
        (request_id, outcome, record), = [row for row in requests if row not in baseline[0]]
        (money_id, entry), = [row for row in money if row not in baseline[1]]
        assert request_id == money_id and outcome == 'complete'
        assert json.loads(record)['money'] == json.loads(entry)['Money']
        assert [json.loads(raw)['model'] for _, _, _, raw in p.seen] == ['baseline', 'recovered']

print('OK: admission money failure rolls back both rows and recovers without upstream replay')
