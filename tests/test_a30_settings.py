"""Native startup rejects a non-loopback operator upstream before serving."""

import subprocess
import sys

from proxy_fixture import Proxy


p = Proxy(sys.argv[1])
p.env['TERM_PROXY_NATIVE'] = '1'
with p:
    p.stop()
    fixture = p.cfg.read_text()
    loopback = f'http://127.0.0.1:{p.up.server_port}/v1'
    assert fixture.count(loopback) == 1
    # Use ordinary HTTPS and never send a request while this config is loaded.
    remote = fixture.replace(loopback, 'https://upstream.invalid/v1')
    remote = remote.replace('allow_insecure_http: true', 'allow_insecure_http: false')
    p.cfg.write_text(remote)
    try:
        try:
            failed = p.cli('--port', str(p.port), '--auth', 'bearer',
                           '--admin-token-file', p.af, '--config', p.cfg,
                           '--state-dir', p.root / 'state')
        except subprocess.TimeoutExpired:
            raise AssertionError('native proxy did not reject the upstream at startup') from None
        assert failed.returncode > 0, 'expected a normal startup error'
        diagnostic = (failed.stderr + failed.stdout).lower()
        assert 'loopback' in diagnostic or '127.0.0.1' in diagnostic, 'expected a loopback requirement diagnostic'
        assert not p.seen, 'startup must not forward requests'
    finally:
        p.cfg.write_text(fixture)

    p.start()
    token = p.issue()['token']
    assert p.api('GET', '/local/models', token=token) == (200, {'data': [{'id': 'tiny'}]})
    assert [(request[0], request[1]) for request in p.seen] == [('GET', '/v1/models')]
