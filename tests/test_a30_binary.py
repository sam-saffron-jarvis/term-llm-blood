"""Verify that the native proxy forwards a sized binary response byte for byte."""

from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import sqlite3
import sys

from proxy_fixture import Proxy


PAYLOAD = bytes((i ^ (i >> 8)) & 255 for i in range(64 * 1024))
CONTENT_TYPE = 'application/octet-stream'


def main():
    p = Proxy(sys.argv[1])
    p.env['TERM_PROXY_NATIVE'] = '1'

    class BinaryUpstream(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != '/v1/models':
                return self.send_error(404)
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            self.send_response(200)
            self.send_header('Content-Type', CONTENT_TYPE)
            self.send_header('Content-Length', str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

    p.up.RequestHandlerClass = BinaryUpstream
    with p:
        token = p.issue()['token']
        with closing(HTTPConnection('127.0.0.1', p.port, timeout=5)) as client:
            client.request('GET', '/local/models', headers={
                'Authorization': 'Bearer ' + token, 'Content-Length': '0',
            })
            with client.getresponse() as response:
                assert response.status == 200, response.status
                assert response.getheader('Content-Type') == CONTENT_TYPE
                actual = response.read()
                assert len(actual) == len(PAYLOAD), len(actual)
                assert actual == PAYLOAD, 'binary response bytes changed'

        p.stop()
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            records = db.execute(
                "SELECT route, method, ltrim(path, '/'), outcome FROM requests"
            ).fetchall()
        assert records == [('local', 'GET', 'models', 'complete')], records

    print('OK: native proxy forwarded all 64 KiB and wrote one complete request record')


if __name__ == '__main__':
    main()
