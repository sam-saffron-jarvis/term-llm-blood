"""SIGTERM drains six held SSE responses and commits their terminal WAL pairs."""
import http.client
from http.server import BaseHTTPRequestHandler
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from threading import Event
from proxy_fixture import Proxy

def main(binary):
    count = 6
    first, pulse, done = b'data: hello\n\n', b'data: still open\n\n', b'data: [DONE]\n\n'
    p = Proxy(binary, flags=['--max-concurrent', str(count)])
    p.env['TERM_PROXY_SHARDS'] = '4'
    p.gate.clear()
    probe = Event()
    class Held(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(first)
            self.wfile.flush()
            probe.wait()
            self.wfile.write(pulse)
            self.wfile.flush()
            p.gate.wait()
            self.wfile.write(done)
    p.up.RequestHandlerClass = Held
    with p, ExitStack() as stack:
        headers = {'Authorization': 'Bearer ' + p.issue()['token'], 'Content-Type': 'application/json'}
        try:
            replies = []
            for _ in range(count):
                c = stack.enter_context(closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=8)))
                c.request('POST', '/local/chat/completions', '{"model":"tiny","stream":true}', headers)
                r = stack.enter_context(closing(c.getresponse()))
                assert r.status == 200 and r.read(len(first)) == first, len(replies)
                replies.append(r)
            p.proc.terminate()
            try:
                code = p.proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise AssertionError(f'proxy exited before release: {code}')
            probe.set()
            for i, r in enumerate(replies):
                assert r.read(len(pulse)) == pulse, ('stream lost during drain', i)
            p.gate.set()
            for i, r in enumerate(replies):
                assert r.read() == done, ('stream truncated', i)
            assert p.proc.wait(timeout=8) == 0, p.proc.returncode
        finally:
            probe.set()
            p.gate.set()
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('SELECT r.outcome FROM requests r JOIN money_history m ON m.request_id = r.id')
            assert rows.fetchall() == [('complete',)] * count
            for table in ('requests', 'money_history'):
                assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone() == (count,), table
if __name__ == '__main__':
    main(sys.argv[1])
