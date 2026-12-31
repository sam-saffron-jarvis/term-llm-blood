"""Verify the bearer-admin state API's sanitized config projection over loopback."""
import http.client
import sys

from proxy_fixture import Proxy


def main():
    endpoint = '/_proxy/api/state'
    with Proxy(sys.argv[1]) as proxy:
        caller = proxy.issue()['token']
        for name, token in (
            ('anonymous', ''),
            ('invalid bearer', 'not-an-admin-token'),
            ('issued caller', caller),
        ):
            status, body = proxy.api('GET', endpoint, token=token)
            assert status == 401, (name, status)
            assert not isinstance(body, dict) or 'config' not in body, name

        conn = http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)
        try:
            conn.request('GET', endpoint, headers={'Authorization': 'Basic ' + proxy.admin})
            response = conn.getresponse()
            response.read()
            assert response.status == 401, ('non-bearer scheme', response.status)
        finally:
            conn.close()

        config = proxy.state().get('config')
        # Exact shape and values reject extra fields such as the credential file
        # path, upstream address, key material, and caller or upstream headers.
        assert config == {
            'providers': {'openai': {'label': 'Local', 'family': 'inference'}},
            'routes': [{
                'name': 'local',
                'profile': 'openai',
                'provider': 'openai',
                'enabled': True,
                'local_prefix': '/local/',
                'allow': ['GET =/models', 'POST =/chat/completions'],
            }],
        }, 'state config does not match the sanitized projection'
        assert config['routes'][0]['enabled'] is True, 'enabled must be a JSON boolean'


if __name__ == '__main__':
    main()
