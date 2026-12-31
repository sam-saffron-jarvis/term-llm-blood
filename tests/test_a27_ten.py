"""Require ten concurrent held SSE responses for one synthetic caller."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import json
from queue import Queue
import sys
from threading import Barrier

from proxy_fixture import Proxy


def main(binary):
    count = 10
    first, done = b'data: hello\n\n', b'data: [DONE]\n\n'
    p = Proxy(binary, flags=['--max-concurrent=10'])
    p.gate.clear()

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.headers.get('Authorization') != 'Bearer ' + p.key or not body.get('stream'):
                return self.send_error(400)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(first)
            self.wfile.flush()
            p.gate.wait()
            self.wfile.write(done)

    p.up.RequestHandlerClass = Upstream
    start, admitted = Barrier(count, timeout=8), Queue()
    with p, ThreadPoolExecutor(max_workers=count) as pool:
        token = p.issue()['token']
        body = json.dumps({'model': 'tiny', 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]})
        def stream(i):
            conn = HTTPConnection('127.0.0.1', p.port, timeout=8)
            try:
                start.wait()
                conn.request('POST', '/local/chat/completions', body,
                             {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
                with conn.getresponse() as response:
                    assert response.status == 200, f'stream {i}: HTTP {response.status}'
                    assert response.read(len(first)) == first, f'stream {i}: missing initial SSE frame'
                    admitted.put(None)
                    assert response.read() == done, f'stream {i}: missing terminal SSE frame'
            except Exception as error:
                admitted.put(error)
                raise
            finally:
                conn.close()
        pending = [pool.submit(stream, i) for i in range(count)]
        try:
            for _ in pending:
                if (error := admitted.get(timeout=9)) is not None:
                    raise error
        finally:
            p.gate.set()
        for future in pending:
            future.result()
main(sys.argv[1])
