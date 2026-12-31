"""Verify exact method/path rules against the synthetic local v1 upstream."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def request(port, token, method, path, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    headers = {'Authorization': 'Bearer ' + token}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


if __name__ == '__main__':
    p = Proxy(sys.argv[1])
    # Reuse the fixture's upstream echo handler for all four methods.
    handler = p.up.RequestHandlerClass
    handler.do_PUT = handler.do_PATCH = handler.do_DELETE = handler.do_POST
    methods = ('POST', 'PUT', 'PATCH', 'DELETE')
    path = '/chat/completions'
    config = p.cfg.read_text()
    original = '"POST =/chat/completions"'
    assert original in config
    p.cfg.write_text(config.replace(original, ', '.join(
        f'"{method} ={path}"' for method in methods), 1))

    with p:
        token = p.issue()['token']
        start = len(p.seen)
        for method in methods:
            payload = {'model': 'tiny', 'marker': method}
            body = None if method == 'DELETE' else json.dumps(payload).encode()
            status, response = request(p.port, token, method, '/local' + path, body)
            assert status == 200, (method, status)
            expected = {'echo': payload} if body is not None else {'data': [{'id': 'tiny'}]}
            assert json.loads(response) == expected, method

        status, _ = request(p.port, token, 'GET', '/local' + path)
        assert status == 403, ('wrong method', status)
        status, _ = request(p.port, token, 'DELETE', '/local' + path + '/extra')
        assert status == 403, ('non-exact path', status)

        seen = p.seen[start:]
        assert [(method, target) for method, target, _, _ in seen] == [
            (method, '/v1' + path) for method in methods
        ]
        for method, _, _, body in seen:
            if method == 'DELETE':
                assert body == b'', method
            else:
                assert json.loads(body) == {'model': 'tiny', 'marker': method}, method
