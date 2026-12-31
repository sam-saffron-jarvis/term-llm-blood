#!/usr/bin/env python3
"""Alternate delegated ChatGPT and Zen models against one isolated discovery."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY_PATH = '/_proxy/client/v2/providers'
TOKEN = 'sk-tlp-' + 'ab' * 32
TAG = 'mixed.fixture-1'
DIRECT_KEY = 'synthetic-mixed-direct-key'
DIRECT_HEADER = 'synthetic-mixed-direct-header'
MOUNTS = {'chatgpt': '/fixture/team/codex/', 'zen': '/fixture/other/paid/'}
MODEL_PATHS = {'chatgpt': MOUNTS['chatgpt'] + 'models?client_version=0.177.1',
               'zen': MOUNTS['zen'] + 'models'}
EXPECTED = {'chatgpt': ['fixture-codex-z', 'fixture-codex-a'],
            'zen': ['fixture/zen-z', 'fixture/zen-a']}


def allowlist(name, side):
    return [*reversed(EXPECTED[name]), f'fixture-{name}-{side}', f'fixture-{name}-absent']


def discovery():
    # Route names need not match provider IDs, and the default is not first.
    return {'revision': 1, 'providers': [
        {'id': name, 'family': 'inference', 'config': {'allowed_models': allowlist(name, 'remote')},
         'routes': [{'name': route, 'profile': name, 'local_prefix': MOUNTS[name], 'websocket': ws}]}
        for name, route, ws in [('zen', 'paid-models', False), ('chatgpt', 'team-codex', True)]
    ]}


def catalog(name, rows):
    first, second = rows
    local, remote = (f'fixture-{name}-{side}' for side in ('local', 'remote'))
    if name == 'chatgpt':
        return {'models': [{'slug': first, 'id': remote, 'visibility': 'hide'},
                           {'slug': local}, {'slug': second.upper()}, {'id': second},
                           {'slug': first}, {'slug': remote}]}
    return {'data': [{'id': item} for item in (first, local, second.upper(), second, first, remote)]}


def check(binary, root):
    replies = {DISCOVERY_PATH: discovery()}
    replies.update((path, catalog(name, EXPECTED[name])) for name, path in MODEL_PATHS.items())
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            requests.append((self.command, self.path, self.headers))
            if self.command == 'GET' and self.path in replies:
                status, payload = 200, replies[self.path]
            else:
                status, payload = 403, {}
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_CONNECT = respond

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        config = root / 'config.yaml'
        config.write_text(f'''default_provider: chatgpt
providers:
  chatgpt:
    model: {EXPECTED['chatgpt'][0]}
    base_url: {origin}/forbidden/direct-codex
    api_key: {DIRECT_KEY}
    allowed_models: {json.dumps(allowlist('chatgpt', 'local'))}
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
  zen:
    model: {EXPECTED['zen'][0]}
    base_url: {origin}/forbidden/direct-zen
    api_key: {DIRECT_KEY}
    allowed_models: {json.dumps(allowlist('zen', 'local'))}
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
proxy:
  url: {origin}
  token: {TOKEN}
  tag: {TAG}
  providers: [chatgpt, zen]
''', encoding='utf-8')
        config.chmod(0o600)
        env = {'PATH': str(binary.parent), 'TERM': 'dumb', 'NO_COLOR': '1', 'LC_ALL': 'C.UTF-8',
               'TERM_LLM_SKIP_UPDATE_CHECK': '1', 'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'}
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        # An accidental fallback to a standard external URL hits the loopback trap.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = origin

        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            for name, selection in [('chatgpt', []), ('zen', ['-p', 'zen']),
                                    ('chatgpt', ['--provider=chatgpt']), ('zen', ['-p', 'zen'])]:
                start = len(requests)
                result = subprocess.run(
                    [str(binary), '--config', str(config), 'models', '--json', *selection],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, timeout=10,
                )
                for secret in (TOKEN, DIRECT_KEY, DIRECT_HEADER):
                    assert secret not in result.stdout + result.stderr, 'fixture value leaked'
                assert result.returncode == 0, f'{name}: models failed (exit {result.returncode})'
                trace = requests[start:]
                assert [(method, path) for method, path, _ in trace] == [
                    ('GET', DISCOVERY_PATH), ('GET', MODEL_PATHS[name]),
                ], f'{name}: unexpected discovery or catalog traffic'
                for _, _, headers in trace:
                    assert headers.get_all('Authorization') == [f'Bearer {TOKEN}.{TAG}'], 'wrong proxy auth'
                    assert 'X-Fixture-Direct' not in headers, 'provider-only header leaked'
                    assert 'ChatGPT-Account-ID' not in headers, 'local account header leaked'
                    for secret in (DIRECT_KEY, DIRECT_HEADER):
                        assert not any(secret in value for value in headers.values()), 'provider value leaked'
                assert [row['id'] for row in json.loads(result.stdout)] == EXPECTED[name], (
                    f'{name}: wrong ID order or exact policy intersection'
                )
        finally:
            server.shutdown()
            thread.join()


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with tempfile.TemporaryDirectory(prefix='a34-mixed-') as directory:
        root = Path(directory).resolve()
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        binary = bin_dir / 'term-llm'
        shutil.copy2(sys.argv[1], binary)
        check(binary, root)
    print('OK: mixed ChatGPT/Zen discovery isolates mounts, policies, and tagged catalog traffic')


if __name__ == '__main__':
    main()
