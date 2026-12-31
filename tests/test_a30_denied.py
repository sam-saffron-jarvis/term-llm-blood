"""Mounted POSTs must pass caller authentication and the route allowlist."""
import sys

from proxy_fixture import Proxy


p = Proxy(sys.argv[1])
p.env['TERM_PROXY_NATIVE'] = '1'
with p:
    token = p.issue()['token']
    unsupported = '/local/responses'
    allowed = '/local/chat/completions'
    body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'hello'}]}

    status, _ = p.api('POST', unsupported, body, token=token)
    assert status == 403, status
    assert not p.seen, 'unsupported request reached upstream'

    status, _ = p.api('POST', unsupported, body, token='')
    assert status == 401, status
    assert not p.seen, 'unauthenticated request reached upstream'

    status, response = p.api('POST', allowed, body, token=token)
    assert status == 200, status
    assert response == {'echo': body}
    assert len(p.seen) == 1, len(p.seen)
    assert p.seen[0][:2] == ('POST', '/v1/chat/completions')
