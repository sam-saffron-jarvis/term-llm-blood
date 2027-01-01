#!/usr/bin/env python3
"""The proxy rejects a second proxy on an occupied loopback port."""

import subprocess
import sys

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '4'
    with p:
        # Use the same binary and valid operator config, but not the owner's state.
        try:
            contender = p.cli(
                '--port', str(p.port), '--auth', 'bearer',
                '--admin-token-file', p.af, '--config', p.cfg,
                '--state-dir', p.root / 'contender-state',
            )
        except subprocess.TimeoutExpired:
            raise AssertionError('second proxy did not reject the occupied port') from None
        assert contender.returncode > 0, f'expected a clean startup failure, got {contender.returncode}'
        assert 'proxy listener unavailable' in contender.stderr, 'expected a listener failure'
        assert p.proc.poll() is None, 'first proxy exited during the collision'
        assert p.api('GET', '/healthz', token='')[0] == 200, 'first proxy is unhealthy'


if __name__ == '__main__':
    main(sys.argv[1])
