"""A native HEAD response must leave the downstream connection ready for GET."""
import http.client
import json
import socket
import sys
import time

from proxy_fixture import Proxy

p = Proxy(sys.argv[1])
p.cfg.write_text(p.cfg.read_text().replace('"GET =/models"', '"GET =/models", "HEAD =/models"'))
models = {'data': [{'id': 'tiny'}]}
body = json.dumps(models).encode()


class Up(p.up.RequestHandlerClass):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        if self.headers.get('Authorization') != 'Bearer ' + p.key:
            self.send_error(401)
            return
        p.seen.append((self.command, self.path))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command == 'GET':
            self.wfile.write(body)

    do_HEAD = do_GET


p.up.RequestHandlerClass = Up
with p:
    issued = p.issue()
    caller = issued['caller']['id']
    headers = (f'Host: 127.0.0.1:{p.port}\r\nAuthorization: Bearer {issued["token"]}\r\n'
               'Content-Length: 0\r\n\r\n').encode()
    with socket.create_connection(('127.0.0.1', p.port), timeout=5) as conn:
        conn.sendall(b'HEAD /local/models HTTP/1.1\r\n' + headers)
        # Do not read ahead: any stray HEAD entity must corrupt the next status line.
        with conn.makefile('rb', buffering=0) as wire:
            assert wire.readline().split()[1:2] == [b'200'], 'HEAD did not return 200'
            while True:
                line = wire.readline()
                if line == b'\r\n':
                    break
                assert line, 'HEAD headers ended prematurely'
        conn.sendall(b'GET /local/models HTTP/1.1\r\n' + headers)
        with http.client.HTTPResponse(conn, method='GET') as response:
            response.begin()
            assert response.status == 200, response.status
            assert json.loads(response.read()) == models
    assert p.seen == [('HEAD', '/v1/models'), ('GET', '/v1/models')], p.seen

    expected = [('GET', 'local', '/models', 200), ('HEAD', 'local', '/models', 200)]
    deadline = time.monotonic() + 5
    while True:
        status, history = p.api('GET', '/_proxy/api/requests?caller=' + caller)
        assert status == 200, status
        rows = sorted((row['method'], row['route'], row['path'], row['status'])
                      for row in history['requests'] if row.get('ended'))
        if rows == expected:
            break
        assert time.monotonic() < deadline, rows
        time.sleep(.02)
