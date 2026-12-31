"""Concurrent caller creation is visible immediately on fresh connections."""
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '4'
    with p:
        revision = p.state()['revision']
        names = [f'concurrent-caller-{i}' for i in range(4)]
        start = Barrier(len(names))

        def create_and_use(name):
            start.wait()
            status, issued = p.api('POST', '/_proxy/api/callers', {
                'name': name, 'revision': revision, 'providers': ['openai'],
            })
            assert status == 201, (name, status)
            token = issued['token']
            # p.api opens a new connection for each call; do not retry the read.
            status, models = p.api('GET', '/local/models', token=token)
            assert status == 200, (name, status)
            assert models == {'data': [{'id': 'tiny'}]}, name
            assert issued['caller']['name'] == name, name
            return issued['caller']['id'], token

        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            issued = list(pool.map(create_and_use, names))

        ids, tokens = zip(*issued)
        assert len(set(ids)) == len(names), 'caller IDs were reused'
        assert len(set(tokens)) == len(names), 'caller tokens were reused'
        callers = p.state()['callers']
        assert sorted((row['name'], row['id']) for row in callers) == sorted(zip(names, ids))


if __name__ == '__main__':
    check(sys.argv[1])
