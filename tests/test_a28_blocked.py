"""An external SQLite writer blocks chat admission, not health checks."""
import http.client
import json
import select
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy

with Proxy(sys.argv[1]) as p:
    token = p.issue()['token']
    payload = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'hello'}]}
    db_uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=rw'
    with closing(sqlite3.connect(db_uri, uri=True)) as db, closing(
        http.client.HTTPConnection('127.0.0.1', p.port, timeout=10)
    ) as chat:
        db.execute('BEGIN IMMEDIATE')
        try:
            chat.request('POST', '/local/chat/completions', json.dumps(payload), {
                'Authorization': 'Bearer ' + token,
                'Content-Type': 'application/json',
            })
            # Give the already-sent POST a chance to reach admission before probing health.
            assert not select.select([chat.sock], [], [], 0.25)[0], 'chat replied while locked'
            status, _ = p.api('GET', '/healthz', token='')
            assert status == 200, status
            assert not p.seen, 'upstream called before admission could commit'
            assert not select.select([chat.sock], [], [], 0)[0], 'chat replied while locked'
        finally:
            db.rollback()

        response = chat.getresponse()
        assert response.status == 200, response.status
        assert json.loads(response.read()) == {'echo': payload}
        assert [(method, path) for method, path, _, _ in p.seen] == [
            ('POST', '/v1/chat/completions'),
        ], 'expected exactly one upstream chat request'

print('OK: health responds during SQLite contention; chat reaches upstream once after rollback')
