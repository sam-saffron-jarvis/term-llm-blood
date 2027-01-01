"""Exercise native HTTP/1.1 HEAD framing and upstream close/redial."""
import http.client
import socket
import sys
from contextlib import closing

from proxy_fixture import Proxy


p = Proxy(sys.argv[1])
p.cfg.write_text(p.cfg.read_text().replace('"GET =/models"', '"GET =/models", "HEAD =/models"'))
expected = ['HEAD', 'GET', 'GET', 'GET']


def payload(i):
    return f'{{"data":[{{"id":"tiny-{i}"}}]}}'.encode()


class Up(p.up.RequestHandlerClass):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        i = len(p.seen)
        if (i >= len(expected) or self.command != expected[i]
                or self.path != '/v1/models'
                or self.headers.get('Authorization') != 'Bearer ' + p.key):
            return self.send_error(400)
        p.seen.append((self.request_version, self.client_address[1]))
        body = payload(i)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        if i == 2:
            self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    do_HEAD = do_GET


p.up.RequestHandlerClass = Up
with p, closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=4)) as client:
    token = p.issue()['token']
    # http.client hides illegal HEAD body bytes; check the wire through EOF.
    with socket.create_connection(('127.0.0.1', p.port), timeout=4) as sock:
        sock.sendall((f'HEAD /local/models HTTP/1.1\r\nHost: 127.0.0.1:{p.port}\r\n'
                      f'Authorization: Bearer {token}\r\nConnection: close\r\n'
                      'Content-Length: 0\r\n\r\n').encode())
        wire = b''.join(iter(lambda: sock.recv(4096), b''))
    head, separator, body = wire.partition(b'\r\n\r\n')
    assert head.split(b'\r\n', 1)[0].split()[:2] == [b'HTTP/1.1', b'200']
    assert separator and body == b'', 'HEAD sent bytes after its headers'

    headers = {'Authorization': 'Bearer ' + token, 'Content-Length': '0'}
    for i in range(1, len(expected)):
        client.request('GET', '/local/models', headers=headers)
        with client.getresponse() as response:
            assert response.status == 200, (i, response.status)
            assert response.read() == payload(i), i

    assert [version for version, _ in p.seen] == ['HTTP/1.1'] * len(expected)
    _, first_get, closing_get, redial_get = [port for _, port in p.seen]
    assert first_get == closing_get, 'second GET did not reuse its upstream socket'
    assert closing_get != redial_get, 'final GET did not redial after upstream close'
