import json
import sys

from proxy_fixture import Proxy


def assert_no_credentials(state, *credentials):
    encoded = json.dumps(state)
    for credential in credentials:
        assert credential and credential not in encoded, 'credential leaked in state'


with Proxy(sys.argv[1]) as p:
    initial = p.state()
    assert type(initial['revision']) is int and initial['revision'] == 1
    assert initial['callers'] == []
    assert_no_credentials(initial, p.admin, p.key)

    issued = p.issue(name='state-demo')
    caller_id = issued['caller']['id']
    state = p.state()
    assert state['revision'] == 1
    caller, = state['callers']
    assert caller['id'] == caller_id and caller['name'] == 'state-demo'
    assert caller['grants'] == ['local'] and caller['revoked'] is False
    assert not {'token', 'digest'}.intersection(caller)
    assert_no_credentials(state, p.admin, p.key, issued['token'])

    status, _ = p.api('DELETE', '/_proxy/api/callers', {'id': caller_id})
    assert status == 200
    state = p.state()
    assert state['revision'] == 1
    caller, = state['callers']
    assert caller['id'] == caller_id and caller['revoked'] is True
    assert not {'token', 'digest'}.intersection(caller)
    assert_no_credentials(state, p.admin, p.key, issued['token'])
