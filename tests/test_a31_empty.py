"""Exact static rules preserve empty and JSON success responses and their history."""
import json
import sys
import time

from proxy_fixture import Proxy


def check():
    p = Proxy(sys.argv[1])
    payload = {'purpose': 'synthetic'}
    created = {'id': 'file-synthetic', 'object': 'file'}
    reply = json.dumps(created).encode()

    class Upstream(p.up.RequestHandlerClass):
        protocol_version = 'HTTP/1.1'

        def do_DELETE(self):
            if self.path != '/v1/files/file-synthetic' or not self.authorized():
                return self.send_error(400)
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            if (self.path != '/v1/files' or not self.authorized()
                    or json.loads(raw or b'{}') != payload):
                return self.send_error(400)
            self.send_response(201)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def authorized(self):
            return self.headers.get('Authorization') == 'Bearer ' + p.key

    p.up.RequestHandlerClass = Upstream
    p.cfg.write_text(p.cfg.read_text().replace(
        '["GET =/models", "POST =/chat/completions"]',
        '["DELETE =/files/file-synthetic", "POST =/files"]',
    ))
    with p:
        issued = p.issue('empty-response')
        token = issued['token']
        assert p.api('DELETE', '/local/files/file-synthetic', token=token) == (204, '')
        assert p.api('POST', '/local/files', payload, token=token) == (201, created)

        endpoint = '/_proxy/api/requests?caller=' + issued['caller']['id']
        expected = [
            ('DELETE', '/files/file-synthetic', 204, 'complete'),
            ('POST', '/files', 201, 'complete'),
        ]
        deadline = time.monotonic() + 5
        while True:
            status, page = p.api('GET', endpoint)
            assert status == 200, status
            rows = sorted((row['method'], row['path'], row['status'], row['outcome'])
                          for row in page['requests'])
            if rows == expected:
                break
            assert time.monotonic() < deadline, rows
            time.sleep(0.05)


if __name__ == '__main__':
    check()
