"""Exercise live grant edits on a single downstream HTTP/1.1 connection."""
import http.client
import json
import sys
import time
from collections import Counter

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as proxy:
        first = proxy.issue('first')
        second = proxy.issue('second')
        first_id = first['caller']['id']
        second_id = second['caller']['id']
        path = '/local/chat/completions'
        payload = {'model': 'tiny', 'messages': []}

        conn = http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)
        try:
            conn.connect()
            original_socket = conn.sock

            def forward(caller, expected):
                assert conn.sock is original_socket, 'client would reconnect'
                conn.request('POST', path, json.dumps(payload), {
                    'Authorization': 'Bearer ' + caller['token'],
                    'Content-Type': 'application/json',
                })
                response = conn.getresponse()
                data = response.read()
                assert response.status == expected, (response.status, expected)
                assert conn.sock is original_socket, 'server closed downstream connection'
                if expected == 200:
                    assert json.loads(data) == {'echo': payload}

            forward(first, 200)
            forward(second, 200)
            status, _ = proxy.api('PUT', '/_proxy/api/callers', {
                'id': second_id, 'revision': proxy.state()['revision'], 'provider_changes': [{'id':'openai','approved':False}],
            })
            assert status == 200, status
            forward(second, 401)  # No live grant: lookup no longer authenticates this caller.
            forward(first, 200)
        finally:
            conn.close()

        assert len(proxy.seen) == 3, len(proxy.seen)
        deadline = time.monotonic() + 5
        while True:
            status, page = proxy.api('GET', '/_proxy/api/requests')
            assert status == 200, status
            records = page['requests']
            if len(records) >= 3 and all(row['status'] == 200 for row in records):
                break
            assert time.monotonic() < deadline, 'expected only completed successful forwards'
            time.sleep(0.02)
        assert Counter(row['caller_id'] for row in records) == {first_id: 2, second_id: 1}


if __name__ == '__main__':
    main(sys.argv[1])
