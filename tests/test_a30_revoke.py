"""Revoking a caller invalidates its next request on an idle keepalive socket."""
import http.client
import sys
from contextlib import closing

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'

    class SizedModels(p.up.RequestHandlerClass):
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            p.seen.append((self.command, self.path))
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            body = b'{"data":[{"id":"tiny"}]}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    p.up.RequestHandlerClass = SizedModels
    with p, closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as client:
        caller = p.issue('idle-keepalive')
        headers = {'Authorization': 'Bearer ' + caller['token'], 'Content-Length': '0'}
        client.connect()
        sock = client.sock
        client.request('GET', '/local/models', headers=headers)
        with client.getresponse() as response:
            assert response.status == 200, response.status
            assert not response.will_close, 'first response did not allow keepalive'
            assert response.read() == b'{"data":[{"id":"tiny"}]}'
        assert client.sock is sock
        assert p.seen == [('GET', '/v1/models')]

        # Revoke over a separate admin connection while the caller socket is idle.
        status, _ = p.api('DELETE', '/_proxy/api/callers', {'id': caller['caller']['id']})
        assert status == 200, status
        client.request('GET', '/local/models', headers=headers)
        assert client.sock is sock, 'second request was sent on a different socket'
        with client.getresponse() as response:
            assert response.status == 401, response.status
            response.read()
        assert p.seen == [('GET', '/v1/models')], 'revoked request reached upstream'


if __name__ == '__main__':
    main(sys.argv[1])
