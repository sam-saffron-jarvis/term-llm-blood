"""Successful proxy requests remain in admin history across a restart."""

import sys
import time

from proxy_fixture import Proxy


HISTORY = '/_proxy/api/requests'
MODELS = '/local/models'
EXPECTED = (200, {'data': [{'id': 'tiny'}]})


def history(proxy, count):
    deadline = time.monotonic() + 5
    while True:
        status, page = proxy.api('GET', HISTORY)
        assert status == 200, status
        rows = page['requests']
        if len(rows) >= count or time.monotonic() >= deadline:
            assert len(rows) == count, (count, len(rows))
            return rows
        time.sleep(0.05)


def check(binary):
    with Proxy(binary) as proxy:
        caller = proxy.issue(name='restart-caller')
        token = caller['token']
        assert proxy.api('GET', MODELS, token=token) == EXPECTED
        first, = history(proxy, 1)
        assert first['id'] and first['seq'] > 0

        proxy.stop()
        proxy.start()
        assert history(proxy, 1) == [first]
        assert proxy.api('GET', MODELS, token=token) == EXPECTED

        newest, oldest = history(proxy, 2)
        assert oldest == first
        assert newest['id'] and newest['id'] != oldest['id']
        assert newest['seq'] > oldest['seq']
        for row in (newest, oldest):
            assert (row['caller_id'], row['route'], row['method'], row['status'], row['outcome']) == (
                caller['caller']['id'], 'local', 'GET', 200, 'complete'
            )


if __name__ == '__main__':
    check(sys.argv[1])
