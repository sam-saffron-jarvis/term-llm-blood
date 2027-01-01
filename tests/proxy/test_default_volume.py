"""A31 native HTTP keep-alive and large request-history export."""
import http.client
import json
import sys
from contextlib import closing

from proxy_fixture import Proxy


COUNT = 150
CALLER = 'volume-' + 'v' * 57
# Long public path keeps even compact history JSON above one 64 KiB buffer.
PATH = '/volume/' + 'p' * 108 + '/' + 'q' * 108
PRIVATE_INPUT = 'synthetic-private-volume-input'


def main(binary):
    proxy = Proxy(binary)
    config = proxy.cfg.read_text().replace('POST =/chat/completions', 'POST =' + PATH)
    proxy.cfg.write_text(config)
    with proxy as p:
        issued = p.issue(CALLER)
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + issued['token']}
        with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=10)) as conn:
            conn.connect()
            first_socket = conn.sock
            for i in range(COUNT):
                assert conn.sock is first_socket, f'connection closed before call {i + 1}'
                body = {'model': f'volume-{i:03}', 'messages': [{'role': 'user', 'content': PRIVATE_INPUT}]}
                conn.request('POST', '/local' + PATH, json.dumps(body), headers)
                response = conn.getresponse()
                raw = response.read()
                assert response.status == 200, (i, response.status)
                assert json.loads(raw).get('echo') == body, f'incorrect reply for call {i + 1}'
        assert len(p.seen) == COUNT, 'wrong number of upstream calls'

        with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=10)) as conn:
            conn.request('GET', '/_proxy/api/requests/export', headers={'Authorization': 'Bearer ' + p.admin})
            response = conn.getresponse()
            raw = response.read()
        assert response.status == 200, response.status
        assert len(raw) > 64 * 1024, f'export only contained {len(raw)} bytes'
        for marker in (p.admin, p.key, issued['token'], PRIVATE_INPUT):
            assert marker.encode() not in raw, 'export disclosed synthetic private data'
        rows = json.loads(raw)['requests']
        assert len(rows) == COUNT, 'missing or extra export rows'
        assert len({row['id'] for row in rows if row['id']}) == COUNT, 'missing or duplicate request IDs'
        for row in rows:
            assert row['caller_id'] == issued['caller']['id'], 'wrong caller'
            assert row['route'] == 'local' and row['method'] == 'POST', 'wrong route or method'
            assert row['path'].endswith(PATH) and row['status'] == 200, 'wrong request path or status'


if __name__ == '__main__':
    main(sys.argv[1])
