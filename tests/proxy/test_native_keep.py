"""Five sized JSON replies over one TCP connection on each side of the proxy."""
import http.client
import json
import sys
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    upstream_sockets = []

    class Upstream(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != '/v1/chat/completions':
                return self.send_error(404)
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            body = self.rfile.read(int(self.headers['Content-Length']))
            reply = json.dumps({'echo': json.loads(body)}).encode()
            upstream_sockets.append(self.connection)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    p.up.RequestHandlerClass = Upstream
    with p:
        headers = {'Authorization': 'Bearer ' + p.issue()['token'],
                   'Content-Type': 'application/json'}
        conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
        try:
            conn.connect()
            downstream = conn.sock
            for i in range(5):
                payload = {'model': 'tiny', 'messages': [
                    {'role': 'user', 'content': f'keepalive probe {i}'}]}
                conn.request('POST', '/local/chat/completions',
                             json.dumps(payload).encode(), headers)
                response = conn.getresponse()
                assert response.status == 200, (i, response.status)
                assert not response.will_close, f'downstream closed on call {i + 1}'
                assert json.loads(response.read()) == {'echo': payload}, i
                assert conn.sock is downstream, f'downstream socket changed on call {i + 1}'
        finally:
            conn.close()

        assert len(upstream_sockets) == 5, len(upstream_sockets)
        assert all(sock is upstream_sockets[0] for sock in upstream_sockets), \
            'the five calls did not share an upstream socket'


if __name__ == '__main__':
    check(sys.argv[1])
