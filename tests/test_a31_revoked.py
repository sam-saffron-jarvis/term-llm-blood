"""Active caller grants are editable; revoked and unknown callers are not."""
import sys

from proxy_fixture import Proxy


CALLERS = '/_proxy/api/callers'
MODELS = '/local/models'


def check(binary):
    with Proxy(binary) as proxy:
        status, issued = proxy.api('POST', CALLERS, {
            'name': 'grant-edit', 'revision': proxy.state()['revision'],
            'providers': ['openai'],
        })
        assert status == 201, status
        caller_id = issued['caller']['id']
        token = issued['token']

        def callers():
            return {row['id']: row for row in proxy.state()['callers']}

        def edit(target, grants):
            status, _ = proxy.api('PUT', CALLERS, {
                'id': target, 'revision': proxy.state()['revision'], 'grants': grants,
            })
            return status

        def models():
            status, _ = proxy.api('GET', MODELS, token=token)
            return status

        status = edit(caller_id, [])
        assert status == 200, status
        assert not callers()[caller_id]['grants'], 'active grant removal did not persist'
        status = edit(caller_id, ['local'])
        assert status == 200, status
        assert callers()[caller_id]['grants'] == ['local'], 'active grant update did not persist'
        status = models()
        assert status == 200, status

        status, _ = proxy.api('DELETE', CALLERS, {'id': caller_id})
        assert status == 200, status
        before = callers()
        assert before[caller_id]['revoked'] is True, 'caller was not revoked'
        upstream_requests = len(proxy.seen)
        status = edit(caller_id, ['local'])
        assert 400 <= status < 500, f'revoked caller edit returned {status}'
        status = models()
        assert status == 401, status
        assert len(proxy.seen) == upstream_requests, 'revoked caller reached upstream'

        unknown = '00000000000000000000000000000000'
        assert unknown not in before
        status = edit(unknown, ['local'])
        assert 400 <= status < 500, f'unknown caller edit returned {status}'
        after = callers()
        assert after.keys() == before.keys(), 'rejected edit changed the caller list'
        assert after[caller_id]['revoked'] is True, 'grant edit reinstated a revoked caller'
        assert after[caller_id]['grants'] == before[caller_id]['grants'], 'rejected edit changed grants'


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: caller grant edits reject revoked and unknown callers')
