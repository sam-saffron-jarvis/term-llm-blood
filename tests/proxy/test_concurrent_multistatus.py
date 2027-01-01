"""Concurrent vendor HTTP failures are forwarded and audited without replay."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
import threading

from proxy_fixture import Proxy

statuses = (200, 429, 503) * 2
path = '/local/chat/completions'
with Proxy(sys.argv[1]) as p:
    arrived = threading.Barrier(len(statuses), timeout=4)
    attempts = []
    names = [f'multistatus-{i}' for i in range(len(statuses))]
    tokens = [p.issue(name)['token'] for name in names]
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'

    def upstream(req):
        if req.headers.get('Authorization') != 'Bearer ' + p.key:
            return req.send_error(401)
        payload = json.loads(req.rfile.read(int(req.headers['Content-Length'])))
        i = int(payload['model'].removeprefix('fixture-'))
        attempts.append((i, req.path))
        # Hold the original calls until every status is in flight; don't gate retries.
        if sum(j == i for j, _ in attempts) == 1:
            arrived.wait()
        wire = json.dumps({'index': i}).encode()
        req.send_response(statuses[i])
        req.send_header('Content-Type', 'application/json')
        req.send_header('Content-Length', str(len(wire)))
        if statuses[i] != 200:
            req.send_header('Retry-After', '0')
        req.end_headers()
        req.wfile.write(wire)

    p.up.RequestHandlerClass.do_POST = upstream

    def request(i):
        response = p.api('POST', path, {'model': f'fixture-{i}', 'messages': []}, tokens[i])
        assert response == (statuses[i], {'index': i} if statuses[i]==200 else {'error': 'proxy request unavailable or not permitted'}), (i, response)
        with closing(sqlite3.connect(uri, uri=True)) as db:
            (request_id, outcome, data, history), = db.execute('''
                SELECT r.id,r.outcome,r.data,m.data FROM requests r
                JOIN money_history m ON m.request_id=r.id
                WHERE json_extract(r.data,'$.caller_name')=?''', (names[i],))
        record, money = json.loads(data), json.loads(history)
        assert outcome == record['outcome'] == ('complete' if statuses[i]==200 else 'error'), (i, outcome)
        assert record['status'] == statuses[i] and record['id'] == request_id
        assert record['caller_id'] == money['DeviceID']
        assert record['route'] == money['Provider'] == 'local'
        assert record['money'] == money['Money']
        assert record['money']['kind'] == 'unspecified'

    with ThreadPoolExecutor(max_workers=len(statuses)) as pool:
        list(pool.map(request, range(len(statuses))))
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for table in ('requests', 'money_history'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (len(statuses),)
    assert Counter(attempts) == Counter((i, '/v1/chat/completions') for i in range(len(statuses)))

print('OK: concurrent 200/429/503 responses each have one terminal audit pair and one upstream call')
