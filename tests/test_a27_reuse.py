"""Two serial caller requests should share an upstream HTTP/1.1 connection."""
import json
import sys
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                self.send_error(401)
                return
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            response = json.dumps({'echo': request}).encode('utf-8')
            seen.append((self.path, self.client_address[1]))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    p.up.RequestHandlerClass = Handler
    with p:
        token = p.issue()['token']
        # Each api() call uses its own downstream TCP connection and drains the body.
        for content in ('first', 'second'):
            body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': content}]}
            status, response = p.api('POST', '/local/chat/completions', body, token=token)
            assert status == 200, status
            assert response == {'echo': body}, response

        paths = [path for path, _ in seen]
        assert paths == ['/v1/chat/completions'] * 2, paths
        ports = {port for _, port in seen}
        assert len(ports) == 1, f'expected one upstream client port, got {sorted(ports)}'


if __name__ == '__main__':
    main(sys.argv[1])
