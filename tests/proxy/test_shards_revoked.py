"""Revocation takes effect on new and already-open connections with eight shards."""

from contextlib import closing
from http.client import HTTPConnection
import json
import sys

from proxy_fixture import Proxy

MODELS = '/local/models'
DISCOVERY = '/_proxy/client/v2/providers'


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '8'
    with p, closing(HTTPConnection('127.0.0.1', p.port, timeout=5)) as client:
        revoked = p.issue('to-revoke')
        token = revoked['token']
        live = p.issue('keep-active')['token']
        client.connect()
        socket = client.sock

        def retained(path, bearer, expected):
            assert client.sock is socket, 'original connection lost before request'
            client.request('GET', path, headers={'Authorization': 'Bearer ' + bearer})
            response = client.getresponse()
            body = response.read()
            assert response.status == expected, ('retained', path, response.status)
            assert client.sock is socket, 'original connection lost after request'
            return json.loads(body)

        def healthy(get):
            assert get(MODELS) == {'data': [{'id': 'tiny'}]}
            assert [item['id'] for item in get(DISCOVERY)['providers']] == ['openai']

        def fresh(path, bearer, expected):
            status, body = p.api('GET', path, token=bearer)
            assert status == expected, ('fresh', path, status)
            return body

        healthy(lambda path: retained(path, token, 200))
        healthy(lambda path: fresh(path, live, 200))
        before = len(p.seen)
        status, _ = p.api('DELETE', '/_proxy/api/callers', {'id': revoked['caller']['id']})
        assert status == 200, status

        # Exercise new accepts repeatedly without asserting how the kernel assigns them.
        for _ in range(16):
            for path in (MODELS, DISCOVERY):
                fresh(path, token, 401)
                retained(path, token, 401)
        assert len(p.seen) == before, 'revoked caller reached upstream'

        healthy(lambda path: fresh(path, live, 200))
        healthy(lambda path: retained(path, live, 200))
        assert len(p.seen) == before + 2


if __name__ == '__main__':
    check(sys.argv[1])
