"""Caller creation honors the declared request media type."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def post_caller(proxy, content_type, body):
    conn = http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)
    try:
        conn.request('POST', '/_proxy/api/callers', body, {
            'Authorization': 'Bearer ' + proxy.admin,
            'Content-Type': content_type,
        })
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


def main():
    with Proxy(sys.argv[1]) as proxy:
        before = proxy.state()
        name = 'caller-content-type'
        body = json.dumps({'name': name, 'revision': before['revision'],
                           'providers': ['openai']}).encode()

        status = post_caller(proxy, 'text/plain', body)
        assert status in (400, 415), status
        rejected = proxy.state()
        assert rejected['revision'] == before['revision'], 'rejection changed revision'
        assert rejected['callers'] == before['callers'], 'rejection changed callers'

        status = post_caller(proxy, 'application/json; charset=utf-8', body)
        assert status == 201, status
        callers = proxy.state()['callers']
        assert len(callers) == len(before['callers']) + 1, 'expected one new caller'
        assert any(caller['name'] == name for caller in callers), 'new caller not found'


if __name__ == '__main__':
    main()
