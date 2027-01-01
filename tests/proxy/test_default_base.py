#!/usr/bin/env python3
"""Exercise the default proxy with a rootless loopback origin and exact rules."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def request(proxy, token, method, path, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)
    try:
        conn.request(method, path, body, {
            'Authorization': 'Bearer ' + token,
            'Content-Type': 'application/json',
        })
        response = conn.getresponse()
        return response.status, response.getheader('Content-Type', ''), response.read()
    finally:
        conn.close()


def main():
    proxy = Proxy(sys.argv[1])
    config = proxy.cfg.read_text().replace('local_prefix: /local/', 'local_prefix: /edge/')
    config = config.replace(f':{proxy.up.server_port}/v1', f':{proxy.up.server_port}')
    proxy.cfg.write_text(config.replace('POST =/chat/completions', 'POST =/responses'))
    with proxy:
        token = proxy.issue()['token']
        payload = b'{ "model": "tiny", "input" : "line\\n\\u2603", "stream": false }'
        stream = payload.replace(b'false', b'true')

        status, content_type, body = request(proxy, token, 'POST', '/edge/responses', payload)
        assert status == 200, status
        assert content_type.split(';', 1)[0] == 'application/json', content_type
        assert json.loads(body) == {'echo': json.loads(payload)}

        status, content_type, body = request(proxy, token, 'POST', '/edge/responses?fixture=1', stream)
        assert status == 200, status
        assert content_type.split(';', 1)[0] == 'text/event-stream', content_type
        assert body == b'data: hello\n\ndata: [DONE]\n\n'

        for method, path in (
            ('POST', '/edge/responses-extra'),
            ('POST', '/edge/responses/next'),
            ('POST', '/edge/v1/responses'),
            ('GET', '/edge/responses'),
            ('POST', '/local/responses'),
        ):
            status, _, _ = request(proxy, token, method, path, payload if method == 'POST' else None)
            assert 400 <= status < 500, (method, path, status)

        assert [(method, path, raw) for method, path, _, raw in proxy.seen] == [
            ('POST', '/responses', payload),
            ('POST', '/responses?fixture=1', stream),
        ]


if __name__ == '__main__':
    main()
