#!/usr/bin/env python3
"""Check filtered request history downloads on the default proxy."""
from contextlib import closing
from http.client import HTTPConnection
import json
import sys
import time

from proxy_fixture import Proxy


HISTORY = '/_proxy/api/requests'
FILTER = '?method=POST'
EXPORT = HISTORY + '/export' + FILTER


def download(proxy, token):
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    with closing(HTTPConnection('127.0.0.1', proxy.port, timeout=5)) as conn:
        conn.request('GET', EXPORT, headers=headers)
        with conn.getresponse() as response:
            return (response.status, response.getheader('Content-Disposition'),
                    response.getheader('Content-Type'), response.read())


def run(binary):
    with Proxy(binary) as proxy:
        caller = proxy.issue('download-caller')['token']
        for text in ('first', 'second'):
            body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': text}]}
            assert proxy.api('POST', '/local/chat/completions', body, token=caller)[0] == 200
        assert proxy.api('GET', '/local/models', token=caller)[0] == 200

        deadline = time.monotonic() + 5
        while True:
            status, history = proxy.api('GET', HISTORY)
            assert status == 200, status
            rows = history['requests']
            if len(rows) == 3 and all(row.get('status') == 200 for row in rows):
                break
            assert time.monotonic() < deadline, 'expected three completed requests'
            time.sleep(0.02)

        expected_ids = [row['id'] for row in rows if row['method'] == 'POST']
        assert len(expected_ids) == len(set(expected_ids)) == 2 and all(expected_ids)
        assert sum(row['method'] == 'GET' for row in rows) == 1
        status, filtered = proxy.api('GET', HISTORY + FILTER)
        assert status == 200, status
        assert [row['id'] for row in filtered['requests']] == expected_ids

        status, disposition, content_type, data = download(proxy, proxy.admin)
        assert status == 200, status
        assert disposition == 'attachment; filename="proxy-requests.json"'
        assert (content_type or '').split(';', 1)[0] == 'application/json'
        downloaded = json.loads(data)['requests']
        assert [row['id'] for row in downloaded] == expected_ids
        assert all(row['method'] == 'POST' for row in downloaded)

        for token in (caller, ''):
            status, disposition, _, data = download(proxy, token)
            assert status in (401, 403), status
            assert disposition is None
            assert all(request_id.encode() not in data for request_id in expected_ids)


if __name__ == '__main__':
    run(sys.argv[1])
