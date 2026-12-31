"""SIGTERM drains two held native SSE streams and commits both ledger pairs."""
from contextlib import ExitStack, closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import sqlite3
from subprocess import TimeoutExpired
import sys
from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    p.gate.clear()
    first = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
    done = b'data: [DONE]\n\n'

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
            if p.gate.wait(timeout=10):
                self.wfile.write(done)

    p.up.RequestHandlerClass = Held
    with p, ExitStack() as stack:
        callers = [p.issue(f'shutdown-{i}') for i in range(2)]
        try:
            replies = []
            for caller in callers:
                c = stack.enter_context(closing(HTTPConnection('127.0.0.1', p.port, timeout=5)))
                c.request('POST', '/local/chat/completions', '{"model":"tiny","stream":true}', {
                    'Authorization': 'Bearer ' + caller['token'],
                    'Content-Type': 'application/json', 'Connection': 'close',
                })
                r = stack.enter_context(closing(c.getresponse()))
                assert r.status == 200 and r.read(len(first)) == first
                replies.append(r)
            p.proc.terminate()
            try:
                code = p.proc.wait(timeout=0.25)
            except TimeoutExpired:
                pass
            else:
                raise AssertionError(f'proxy exited with both streams held: {code}')
            p.gate.set()
            for r in replies:
                assert r.read() == done, 'SSE was truncated during shutdown'
            assert p.proc.wait(timeout=6) == 0, p.proc.returncode
        finally:
            p.gate.set()
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('SELECT r.caller, r.outcome FROM requests r '
                              'JOIN money_history m ON m.request_id = r.id ORDER BY r.caller').fetchall()
            assert rows == sorted((c['caller']['id'], 'complete') for c in callers), rows
            for table in ('requests', 'money_history'):
                assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone() == (2,), table

if __name__ == '__main__':
    main(sys.argv[1])
