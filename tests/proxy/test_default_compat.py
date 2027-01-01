"""Round-trip private proxy state from sharded legacy to native to legacy."""

import json
import sys
import time

from proxy_fixture import Proxy

CALLERS = '/_proxy/api/callers'
MODELS = '/local/models'


def public(obj, secrets):
    text = json.dumps(obj)
    assert not any(secret in text for secret in secrets), 'credential in public API response'
    return obj


def history(p, count, secrets):
    deadline = time.monotonic() + 5
    while True:
        status, page = p.api('GET', '/_proxy/api/requests')
        assert status == 200, status
        rows = public(page, secrets)['requests']
        assert len(rows) <= count
        if len(rows) == count and all(row.get('ended') for row in rows):
            return rows
        assert time.monotonic() < deadline, 'history did not settle'
        time.sleep(0.05)


def issue(p, name, revision, secrets):
    status, result = p.api('POST', CALLERS, dict(name=name, revision=revision, providers=['openai']))
    assert status == 201, status
    secrets.append(result['token'])
    return result['caller']['id'], result['token']


def check(p):
    secrets = [p.admin, p.key]
    p.env['TERM_PROXY_SHARDS'] = '2'
    with p:
        revision = public(p.state(), secrets)['revision']
        legacy = issue(p, 'legacy-caller', revision, secrets)
        retained = []
        caller = legacy
        for index, shards in enumerate(('2', None, '1')):
            if index:
                p.stop()
                if shards is None:
                    del p.env['TERM_PROXY_SHARDS']
                else:
                    p.env['TERM_PROXY_SHARDS'] = shards
                p.start()
            state = public(p.state(), secrets)
            assert state['revision'] == revision
            callers = {item['id']: item for item in state['callers']}
            assert callers[caller[0]]['grants'] == ['local'] and not callers[caller[0]]['revoked']
            assert history(p, index, secrets) == retained
            assert p.api('GET', MODELS, token=caller[1]) == (200, {'data': [{'id': 'tiny'}]})
            row, *older = history(p, index + 1, secrets)
            assert older == retained and row['seq'] > (older[0]['seq'] if older else 0)
            assert (row['caller_id'], row['route'], row['status'], row['outcome']) == (caller[0], 'local', 200, 'complete')
            retained = [row, *older]
            if index == 1:
                caller = issue(p, 'native-caller', revision, secrets)


if __name__ == '__main__':
    check(Proxy(sys.argv[1]))
