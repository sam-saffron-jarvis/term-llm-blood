"""Switch upstream origins over one downstream socket using a persisted caller."""
import http.client
import json
import sys
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


def upstream(fixture, model):
    class Models(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_GET(self):
            fixture.seen.append(self.path)
            if self.path != '/v1/models':
                return self.send_error(404)
            if self.headers.get('Authorization') != 'Bearer ' + fixture.key:
                return self.send_error(401)
            body = json.dumps({'data': [{'id': model}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    fixture.up.RequestHandlerClass = Models


def check(binary):
    with ExitStack() as cleanup:
        primary = Proxy(binary)
        cleanup.callback(primary.__exit__)
        second = Proxy(binary)
        cleanup.callback(second.__exit__)
        second.key = primary.key
        upstream(primary, 'tiny-local')
        upstream(second, 'tiny-alternate')
        catalog, route = primary.cfg.read_text().split('\nroutes:\n', 1)
        catalog = catalog.replace('providers:\n', 'providers:\n  alternate: {label: Alternate}\n', 1)
        alternate = (route.replace('name: local', 'name: alternate', 1)
                     .replace('provider: openai', 'provider: alternate', 1)
                     .replace('/local/', '/alternate/', 1)
                     .replace(f':{primary.up.server_port}/v1', f':{second.up.server_port}/v1', 1))
        primary.cfg.write_text(catalog + '\nroutes:\n' + route + alternate)
        primary.start()
        caller = primary.issue('switch-caller', ['openai', 'alternate'])
        headers = {'Authorization': 'Bearer ' + caller['token']}
        for mounts in [('local', 'alternate', 'local', 'alternate'), ('alternate', 'local')]:
            with closing(http.client.HTTPConnection('127.0.0.1', primary.port, timeout=5)) as conn:
                conn.connect()
                downstream = conn.sock
                for mount in mounts:
                    conn.request('GET', f'/{mount}/models', headers=headers)
                    reply = conn.getresponse()
                    assert reply.status == 200 and not reply.will_close, (mount, reply.status)
                    assert json.loads(reply.read()) == {'data': [{'id': f'tiny-{mount}'}]}, mount
                    assert conn.sock is downstream, mount
            if len(mounts) == 4:
                primary.stop()
                primary.start()
                assert any(row['id'] == caller['caller']['id'] for row in primary.state()['callers'])
        assert primary.seen == second.seen == ['/v1/models'] * 3

if __name__ == '__main__':
    check(sys.argv[1])
