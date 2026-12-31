"""Tiny POSTs must finish and persist while two SSE replies are held open."""
import http.client
import json
import sqlite3
import sys
import threading
from contextlib import ExitStack, closing

from proxy_fixture import Proxy


class HeldGate(threading.Event):
    def wait(self, timeout=None):
        # Do not let the fixture's fallback timeout release either stream.
        # Client sockets have timeouts, and Proxy.__exit__ sets this gate.
        return super().wait()


p = Proxy(sys.argv[1])
p.env['TERM_PROXY_NATIVE'] = '1'
p.gate = HeldGate()
with p, ExitStack() as stack:
    headers = {'Authorization': 'Bearer ' + p.issue()['token'],
               'Content-Type': 'application/json'}
    db_uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    db = stack.enter_context(closing(sqlite3.connect(db_uri, uri=True)))

    def send(i, stream=False):
        client = stack.enter_context(closing(http.client.HTTPConnection(
            '127.0.0.1', p.port, timeout=5)))
        body = {'model': 'tiny', 'stream': stream,
                'messages': [{'role': 'user', 'content': str(i)}]}
        client.request('POST', '/local/chat/completions', json.dumps(body), headers)
        return client, body

    def response(client):
        reply = stack.enter_context(closing(client.getresponse()))
        assert reply.status == 200, reply.status
        return reply

    def pairs(count):
        rows = db.execute('SELECT r.id,r.outcome FROM requests r '
                          'JOIN money_history m ON m.request_id=r.id').fetchall()
        assert len(rows) == len(dict(rows)) == count, rows
        for table in ('requests', 'money_history'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (count,), table
        return dict(rows)

    held = [send(i, stream=True)[0] for i in range(2)]
    streams = [response(client) for client in held]
    for reply in streams:
        assert reply.read(len(b'data: hello\n\n')) == b'data: hello\n\n'
    pending = pairs(2)
    assert set(pending.values()) == {'unknown'}, pending

    # Issue every tiny request on its own socket before waiting for any reply.
    tiny = [send(i) for i in range(2, 6)]
    for client, body in tiny:
        assert json.loads(response(client).read()) == {'echo': body}
    mixed = pairs(6)
    assert {key: value for key, value in mixed.items() if value == 'unknown'} == pending
    assert list(mixed.values()).count('complete') == 4, mixed

    p.gate.set()
    for reply in streams:
        assert reply.read() == b'data: [DONE]\n\n'
    assert pairs(6) == dict.fromkeys(mixed, 'complete')

print('OK: four tiny POSTs completed with paired records before either stream was released')
