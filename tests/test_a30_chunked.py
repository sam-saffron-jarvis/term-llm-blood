"""Meter an SSE event split across HTTP/1.1 transfer chunks."""
from contextlib import closing
from http.client import HTTPConnection
import json
import sqlite3
import sys
import time

from proxy_fixture import Proxy


CHUNKS = (
    b'data: {"model":"tiny","choices":[{"index":0,"delta":{"content":"hello"}}],"usage":null}\n\n'
    b'da',
    b'ta: {"model":"tiny","choices":[],"usage":{"prompt_tokens":1',
    b'7,"completion_tokens":5,"total_tokens":22}}\n',
    b'\ndata: [DONE]\n\n',
)


def check(binary):
    p = Proxy(binary, meter=True)
    p.env['TERM_PROXY_NATIVE'] = '1'

    class Up(p.up.RequestHandlerClass):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            if (self.path != '/v1/chat/completions'
                    or self.headers.get('Authorization') != 'Bearer ' + p.key
                    or json.loads(raw).get('stream') is not True):
                return self.send_error(400)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for chunk in CHUNKS:
                self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
            self.wfile.write(b'0\r\n\r\n')

    p.up.RequestHandlerClass = Up
    with p:
        token = p.issue()['token']
        body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'test'}],
                'stream': True, 'stream_options': {'include_usage': True}}
        with closing(HTTPConnection('127.0.0.1', p.port, timeout=5)) as conn:
            conn.request('POST', '/local/chat/completions', json.dumps(body),
                         {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.headers.get_content_type() == 'text/event-stream'
            assert response.read() == b''.join(CHUNKS), 'proxy changed the SSE bytes'

        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for _ in range(100):
                rows = db.execute("SELECT data FROM requests WHERE method='POST' AND route='local'").fetchall()
                assert len(rows) <= 1, 'duplicate request records'
                usage = json.loads(rows[0][0]).get('usage', {}).get('usage') if rows else None
                if usage is not None:
                    break
                time.sleep(0.02)
        assert usage is not None, 'final usage was not persisted'
        for key, expected in {'input': 17, 'output': 5, 'total': 22}.items():
            assert type(usage.get(key)) is int and usage[key] == expected, (key, usage.get(key))


if __name__ == '__main__':
    check(sys.argv[1])
