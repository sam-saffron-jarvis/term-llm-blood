"""Eight shards preserve exact bodies and ledger pairs for 64 calls."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import sqlite3
import sys
from threading import Barrier

from proxy_fixture import Proxy


def main(binary):
    count = 8
    path = '/chat/completions'
    p = Proxy(binary, flags=['--max-concurrent', str(count)])
    p.env['TERM_PROXY_SHARDS'] = str(count)
    p.up.socket.listen(32)  # Allow all eight clients to connect in the same round.
    start = Barrier(count, timeout=15)
    payloads = [[{'model': 'tiny', 'messages': [{'role': 'user', 'content': f'{i}:{j} café'}]}
                 for j in range(count)] for i in range(count)]

    with p:
        callers = [p.issue(f'eight-{i}') for i in range(count)]
        names = {c['caller']['id']: f'eight-{i}' for i, c in enumerate(callers)}

        def client(i):
            headers = {'Authorization': 'Bearer ' + callers[i]['token'],
                       'Content-Type': 'application/json'}
            with closing(HTTPConnection('127.0.0.1', p.port, timeout=15)) as conn:
                for j, payload in enumerate(payloads[i]):
                    start.wait()
                    conn.request('POST', '/local' + path, json.dumps(payload).encode(), headers)
                    with conn.getresponse() as reply:
                        assert reply.status == 200, (i, j, reply.status)
                        assert reply.read() == json.dumps({'echo': payload}).encode(), (i, j)

        with ThreadPoolExecutor(max_workers=count) as pool:
            list(pool.map(client, range(count)))

        expected = Counter(('POST', '/v1' + path, json.dumps(body).encode())
                           for batch in payloads for body in batch)
        assert Counter((method, target, raw) for method, target, _, raw in p.seen) == expected

        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for table in ('requests', 'money_history'):
                assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (count**2,), table
            pairs = db.execute('''SELECT r.id, r.caller, r.outcome, r.data, m.data
                                  FROM requests r JOIN money_history m
                                  ON r.id = m.request_id AND r.caller = m.caller''').fetchall()
        assert len(pairs) == len({row[0] for row in pairs}) == count**2
        assert Counter(row[1] for row in pairs) == Counter({caller: count for caller in names})
        for request_id, caller, outcome, request_raw, money_raw in pairs:
            request, money = json.loads(request_raw), json.loads(money_raw)
            assert request['id'] == request_id and request['caller_name'] == names[caller]
            assert request['caller_id'] == money['DeviceID'] == caller
            assert outcome == request['outcome'] == 'complete' and request['status'] == 200
            assert request['money'] == money['Money']
    print('OK: 64 exact responses and unique ledger pairs; no upstream replay')


if __name__ == '__main__':
    main(sys.argv[1])
