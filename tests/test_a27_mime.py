"""Verify that the proxy forwards a binary models response without modification."""
import http.client
import sys
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


def main(binary):
    payload = bytes(range(256)) * 255 + bytes(range(255, -1, -1))
    mime = 'application/octet-stream'
    p = Proxy(binary)

    class BinaryModels(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != '/v1/models':
                self.send_error(404)
                return
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                self.send_error(401)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    p.up.RequestHandlerClass = BinaryModels
    with p:
        token = p.issue()['token']
        conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
        try:
            conn.request('GET', '/local/models', headers={'Authorization': 'Bearer ' + token})
            with conn.getresponse() as response:
                assert response.status == 200, response.status
                content_type = response.getheader('Content-Type')
                assert content_type == mime, content_type
                body = response.read()
                assert len(body) == 64 * 1024, f'got {len(body)} bytes'
                assert body == payload, 'binary response differs from upstream payload'
        finally:
            conn.close()


if __name__ == '__main__':
    main(sys.argv[1])
