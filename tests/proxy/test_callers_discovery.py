import sys

from proxy_fixture import Proxy


def main():
    with Proxy(sys.argv[1]) as p:
        revision = p.state()['revision']
        token = p.issue()['token']
        expected = {
            'revision': revision,
            'providers': [{
                'id': 'openai',
                'family': 'inference',
                'routes': [{
                    'name': 'local',
                    'local_prefix': '/local/',
                    'profile': 'openai',
                    'websocket': False,
                }],
            }],
            'defaults': {},
        }
        before = list(p.seen)
        actual = p.discovery(token)
        assert actual == expected, (actual, expected)
        assert type(actual['revision']) is int, actual
        assert actual['providers'][0]['routes'][0]['websocket'] is False, actual
        assert p.seen == before, p.seen


if __name__ == '__main__':
    main()
