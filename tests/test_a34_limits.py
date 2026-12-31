#!/usr/bin/env python3
"""Stop a delegated Gemini catalog after 32 pages, without publishing it."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/gemini/'
CATALOG = MOUNT + 'models'
TOKEN = 'sk-tlp-' + 'e' * 64
MODEL = 'fixture-gemini-allowed'
PAGE_LIMIT = 32


def check(source):
    requests = []
    discovery = {'revision': 1, 'providers': [{
        'id': 'gemini', 'family': 'inference',
        'routes': [{'name': 'gemini', 'profile': 'gemini',
                    'local_prefix': MOUNT, 'websocket': False}],
        'config': {'allowed_models': [MODEL]},
    }]}
    catalog_paths = [CATALOG] + [
        f'{CATALOG}?pageToken=fixture-cursor-{page}' for page in range(1, PAGE_LIMIT)
    ]
    expected = [('GET', DISCOVERY), *[('GET', path) for path in catalog_paths]]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            step = len(requests)
            request = (self.command, self.path)
            requests.append(request)
            if step >= len(expected) or request != expected[step]:
                self.send_error(404, 'unexpected fixture request')
                return
            if step == 0:
                payload = discovery
            else:
                # Identical model rows never end the listing. Every page advertises
                # a fresh continuation, including page 32, so this is not a cycle.
                payload = {'models': [{'name': f'models/{MODEL}',
                                       'supportedGenerationMethods': ['generateContent']}],
                           'nextPageToken': f'fixture-cursor-{step}'}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_CONNECT = respond

    with tempfile.TemporaryDirectory(prefix='a34-limits-') as temp, \
            HTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, name in (('HOME', 'home'), ('PATH', 'bin'), ('TMPDIR', 'tmp'),
                          ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
                          ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                          ('XDG_RUNTIME_DIR', 'runtime')):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        binary = Path(env['PATH']) / 'term-llm'
        shutil.copy2(source, binary)
        url = f'http://127.0.0.1:{server.server_port}'
        # Reject even an accidental upstream request at the loopback fixture.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.write_text(
            f'default_provider: gemini\nproviders:\n  gemini:\n    type: gemini\n'
            f'    base_url: {url}/blocked-direct\n    allowed_models: [{MODEL}]\n'
            f'proxy:\n  url: {url}\n  token: {TOKEN}\n  providers: [gemini]\n',
            encoding='utf-8',
        )
        config.chmod(0o600)
        server_thread = threading.Thread(target=server.serve_forever,
                                         kwargs={'poll_interval': 0.02}, daemon=True)
        server_thread.start()
        try:
            result = subprocess.run(
                [str(binary), 'models', '--provider', 'gemini', '--json'],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=10,
            )
        finally:
            server.shutdown()
            server_thread.join()

    assert requests == expected, ('unexpected request sequence', len(requests), len(expected))
    assert result.returncode > 0, ('expected a catalog error', result.returncode)
    assert not result.stdout, 'an incomplete catalog was published'
    assert result.stderr.strip(), 'missing catalog error diagnostic'
    assert not any(value in result.stderr for value in (TOKEN, MODEL, 'fixture-cursor-')), (
        'catalog error exposed fixture data')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: delegated Gemini catalog stops at 32 pages without publishing')
