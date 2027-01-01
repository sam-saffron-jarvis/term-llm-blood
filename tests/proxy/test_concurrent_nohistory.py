"""Contended admissions and completions persist audit metadata, not HTTP content."""
import http.client
import json
import select
import sqlite3
import sys
from contextlib import ExitStack, closing

from proxy_fixture import Proxy

with Proxy(sys.argv[1]) as p, ExitStack() as stack:
    tokens = [p.issue(f'nohistory-{i}')['token'] for i in range(4)]
    bodies = [f'nohistory-prompt-{i}' for i in range(4)]
    headers = [f'nohistory-header-{i}' for i in range(4)]
    markers = [*bodies, *headers, *tokens, p.key, 'X-Nohistory-Probe']
    db = stack.enter_context(closing(sqlite3.connect(p.root/'state/blood-proxy.sqlite3')))
    clients = [stack.enter_context(closing(http.client.HTTPConnection(
        '127.0.0.1', p.port, timeout=8))) for _ in tokens]

    def pairs(outcome, kind):
        rows = db.execute('SELECT r.id,r.seq,r.outcome,r.data,m.data FROM requests r '
                          'JOIN money_history m ON m.request_id=r.id ORDER BY r.seq').fetchall()
        for table in ('requests', 'money_history'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (4,), table
        assert len(rows) == 4 and len({row[0] for row in rows}) == 4
        for _, _, actual, request, money in rows:
            assert actual == outcome, actual
            for table, data in (('requests', request), ('money_history', money)):
                assert not any(marker.lower() in data.lower() for marker in markers), table
            record, entry = json.loads(request), json.loads(money)
            assert entry['DeviceID'] == record['caller_id']
            assert entry['Money'] == record['money'] and entry['Money']['kind'] == kind
        return [(request_id, seq) for request_id, seq, *_ in rows]

    p.gate.clear()
    db.execute('BEGIN IMMEDIATE')
    try:
        # Send all four on independent sockets without waiting for any reply.
        for c, token, prompt, probe in zip(clients, tokens, bodies, headers):
            c.request('POST', '/local/chat/completions', json.dumps({
                'stream': True, 'messages': [{'role': 'user', 'content': prompt}],
            }), {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json',
                 'X-Nohistory-Probe': probe})
        assert not select.select([c.sock for c in clients], [], [], 0.2)[0], 'reply before release'
        assert not p.seen, 'upstream contacted before admission could commit'
        for table in ('requests', 'money_history'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (0,), table
    finally:
        db.rollback()

    responses = [stack.enter_context(closing(c.getresponse())) for c in clients]
    for response in responses:
        assert response.status == 200, response.status
        assert response.readline() == b'data: hello\n'
    pending = pairs('unknown', 'unmeasured')
    forwarded = [json.loads(raw)['messages'][0]['content'] for _, _, _, raw in p.seen]
    assert sorted(forwarded) == sorted(bodies), 'missing or replayed upstream request'
    p.gate.set()
    for response in responses:
        assert response.read().endswith(b'data: [DONE]\n\n')
    assert pairs('complete', 'unspecified') == pending

print('OK: four contended requests completed without retaining HTTP content')
