"""Exercise proxy option validation and the token auth alias on loopback."""
import sys

from proxy_fixture import Proxy


LIMITS = (
    ('--request-timeout', '2s', '-1s', '24h1s'),
    ('--retention-days', '7', '-1', '3651'),
    ('--max-body-bytes', '4096', '-1', '1073741825'),
    ('--max-concurrent', '2', '-1', '1025'),
)


def rejected(p, label, *args):
    result = p.cli(*args)
    assert result.returncode > 0, (label, result.returncode)
    assert (result.stderr + result.stdout).strip(), (label, 'missing diagnostic')


def main():
    flags = ['--auth', 'token']
    for flag, valid, _, _ in LIMITS:
        flags.extend((flag, valid))
    p = Proxy(sys.argv[1], flags=flags)
    try:
        state = p.root / 'state'
        port = ('--port', str(p.port))
        start = (*port, '--auth', 'bearer', '--admin-token-file', p.af,
                 '--config', p.cfg, '--state-dir', state)
        for flag, _, negative, excessive in LIMITS:
            for value in ('invalid', negative, excessive):
                label = f'{flag} {value}'
                rejected(p, label, *start, flag, value)
                assert not state.exists(), (label, 'created proxy state')

        p.start()
        assert p.api('GET', '/healthz', token='')[0] == 200
        p.state()  # Authenticated request using the admin token file.
        health = ('health', *port)
        assert p.cli(*health).returncode == 0, 'baseline health failed'
        server_only = [(flag, valid) for flag, valid, _, _ in LIMITS]
        server_only.extend((('--auth', 'token'), ('--config', p.cfg),
                            ('--state-dir', state), ('--admin-token-file', p.af)))
        for flag, value in server_only:
            rejected(p, f'health {flag}', *health, flag, value)
    finally:
        p.__exit__()


if __name__ == '__main__':
    main()
