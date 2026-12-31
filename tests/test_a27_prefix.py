"""Compare an exact route with a wildcard allow entry on a loopback upstream."""
import sys

from proxy_fixture import Proxy


def check(p, token, resource, expected_upstream=None):
    before = len(p.seen)
    status, body = p.api('GET', '/local/' + resource, token=token)
    forwarded = [(method, path) for method, path, _, _ in p.seen[before:]]
    if expected_upstream is None:
        assert status == 403, (resource, status)
        assert not forwarded, (resource, forwarded)
    else:
        assert status == 200, (resource, status)
        assert body == {'data': [{'id': 'tiny'}]}, resource
        assert forwarded == [('GET', expected_upstream)], forwarded


def main(binary):
    for wildcard in (False, True):
        p = Proxy(binary)
        if wildcard:
            config = p.cfg.read_text()
            exact = '"GET =/models"'
            assert config.count(exact) == 1
            p.cfg.write_text(config.replace(exact, exact + ', "GET /models/*"'))
        with p:
            token = p.issue()['token']
            check(p, token, 'models', '/v1/models')
            check(p, token, 'models/tiny', '/v1/models/tiny' if wildcard else None)
            check(p, token, 'models-extra/tiny')


if __name__ == '__main__':
    main(sys.argv[1])
