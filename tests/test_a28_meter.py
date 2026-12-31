"""Concurrent JSON replies keep their observed usage on the correct audit pair."""
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from threading import Barrier

from proxy_fixture import Proxy

fixtures = {'meter-one': (19, 7), 'meter-two': (43, 11)}
replies = {
    name: {'id': name, 'model': name, 'object': 'chat.completion', 'choices': [],
           'usage': {'prompt_tokens': i, 'completion_tokens': o, 'total_tokens': i + o}}
    for name, (i, o) in fixtures.items()
}

p = Proxy(sys.argv[1], meter=True)
arrived = Barrier(2, timeout=4)


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.headers.get('Authorization') != 'Bearer ' + p.key:
            return self.send_error(401)
        assert self.path == '/v1/chat/completions'
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        body = json.dumps(replies[request['model']]).encode()
        arrived.wait()  # Both upstream requests must be live before either reply.
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


p.up.RequestHandlerClass = Upstream
with p:
    tokens = {name: p.issue(name)['token'] for name in fixtures}

    def call(name):
        status, body = p.api('POST', '/local/chat/completions',
                             {'model': name, 'messages': []}, token=tokens[name])
        assert status == 200, status
        assert body == replies[name], name

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(call, fixtures))

    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute('SELECT r.id, r.outcome, r.data, m.data FROM requests r '
                          'LEFT JOIN money_history m ON m.request_id = r.id').fetchall()
        assert len(rows) == db.execute('SELECT count(*) FROM money_history').fetchone()[0] == 2
    names = set()
    for request_id, outcome, record, money in rows:
        assert outcome == 'complete' and money is not None
        meta, entry = json.loads(record), json.loads(money)
        name = meta['caller_name']
        names.add(name)
        i, o = fixtures[name]
        assert meta['id'] == request_id and entry['DeviceID'] == meta['caller_id']
        assert meta['money'] == entry['Money']
        assert meta['usage'] == entry['usage'] == {'usage': {'input': i, 'output': o, 'total': i + o}}
    assert names == set(fixtures)
print('OK: concurrent JSON usage matched to both request IDs and money entries')
