"""A sharded proxy owns its state until graceful exit, even across ports."""

import socket
import sys

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '4'
    models = '/local/models'
    expected = (200, {'data': [{'id': 'tiny'}]})

    with p:
        token = p.issue('before-contention')['token']
        assert p.api('GET', models, token=token) == expected
        discovery = p.discovery(token)

        # Use a different free port so a listener collision cannot mask a missing lock.
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            second_port = sock.getsockname()[1]
        assert second_port != p.port
        contender = p.cli('--port', str(second_port), '--auth', 'bearer',
                          '--admin-token-file', p.af, '--config', p.cfg,
                          '--state-dir', p.root / 'state')
        assert contender.returncode > 0, 'second proxy did not reject shared state'
        assert p.api('GET', models, token=token) == expected
        another_token = p.issue('after-contention')['token']
        assert p.api('GET', models, token=another_token) == expected

        owner = p.proc
        p.stop()
        assert owner.returncode == 0, 'owner did not shut down cleanly'
        p.port = second_port
        p.url = f'http://127.0.0.1:{second_port}'
        p.start()

        assert p.discovery(token) == discovery, 'persisted grants changed'
        assert p.api('GET', models, token=token) == expected
        assert p.api('GET', models, token=another_token) == expected


if __name__ == '__main__':
    main(sys.argv[1])
