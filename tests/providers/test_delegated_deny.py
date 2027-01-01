#!/usr/bin/env python3
"""Reject malformed delegated inference discovery before any provider request.

Usage: python3 -B tests/providers/test_delegated_deny.py /absolute/path/to/term-llm
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


NAME = 'openrouter'
MODEL = 'fixture-deny-model'
TOKEN = 'synthetic-fixture-token-1234'
DIRECT_KEY = 'synthetic-direct-deny-key-1234'
BODY_MARKER = 'synthetic-discovery-body-do-not-print'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/openrouter/'


def route(name=NAME, profile=NAME, mount=MOUNT):
    return dict(name=name, profile=profile, local_prefix=mount, websocket=False)


def provider(name=NAME, *routes):
    return dict(id=name, family='inference', routes=list(routes) or [route()])


def reject(binary, root, case, providers):
    body = json.dumps(dict(revision=1, providers=providers, fixture_marker=BODY_MARKER)).encode()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def respond(self):
            discover = self.command == 'GET' and self.path == DISCOVERY
            authorized = self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']
            requests.append((self.command, discover, authorized))
            status = 200 if discover and authorized else 403
            payload = body if status == 200 else b'{}'
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            if self.command != 'HEAD':
                try:
                    self.wfile.write(payload)
                except ConnectionError:
                    pass

        do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = respond

    home = root / case
    home.mkdir(mode=0o700)
    config = home / 'fixture.yaml'
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        config.write_text(f'''default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {MODEL}
    api_key: {DIRECT_KEY}
    base_url: {origin}/direct-trap
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{NAME}]
''', encoding='utf-8')
        # Both configured endpoints are loopback. Trap curl/Go default-host
        # regressions on the same listener instead of letting them egress.
        env = dict(HOME=str(home), PATH=str(binary.parent), TMPDIR=str(home),
                   XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home),
                   XDG_DATA_HOME=str(home), XDG_STATE_HOME=str(home),
                   XDG_RUNTIME_DIR=str(home), TERM='dumb', NO_COLOR='1',
                   TERM_LLM_SKIP_UPDATE_CHECK='1',
                   NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        env.update({key: origin for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
                                            'http_proxy', 'https_proxy', 'all_proxy')})
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), '--config', str(config), '--no-session', 'ask',
                 '--text', '--no-spinner', '-p', f'{NAME}:{MODEL}',
                 '--no-search', '--tools', 'none', 'synthetic delegated denial test'],
                cwd=home, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
            )
        finally:
            server.shutdown()
            thread.join()

    output = result.stdout + result.stderr
    for value in (TOKEN, DIRECT_KEY, BODY_MARKER):
        assert value.encode() not in output, f'{case}: unredacted diagnostic'
    assert requests == [('GET', True, True)], f'{case}: expected only authenticated discovery; got {requests}'
    assert result.returncode > 0, f'{case}: expected graceful failure, got status {result.returncode}'
    assert not result.stdout and result.stderr.strip(), f'{case}: expected stderr-only diagnostic'


def main(source):
    cases = {
        'wrong-profile': [provider(NAME, route(profile='xai'))],
        'duplicate-provider': [provider(), provider(NAME, route('other', mount='/fixture/other/'))],
        'duplicate-route': [provider(NAME, route('shared-backend')),
                            provider('vllm', route('shared-backend', 'vllm', '/fixture/vllm/'))],
        'duplicate-mount': [provider(), provider('vllm', route('vllm', 'vllm'))],
        'wrong-identity': [provider('unrelated-provider')],
    }
    with TemporaryDirectory(prefix='blood-a33-deny-') as temp:
        root = Path(temp)
        (root / 'bin').mkdir(mode=0o700)
        binary = root / 'bin' / 'term-llm'
        shutil.copy2(source, binary)  # Deliberately no term-llm-provider-sdk sibling.
        for case, providers in cases.items():
            reject(binary, root, case, providers)
    print(f'OK: {len(cases)} delegated discovery denials before provider traffic')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    main(Path(sys.argv[1]))
