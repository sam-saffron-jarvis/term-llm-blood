#!/usr/bin/env python3
"""Reject invalid delegated ACP routes before bootstrap or any agy invocation."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'sk-tlp-fixture-routefail-never-live-123456'
MODEL = 'gemini-4-neon-high'
OTHER = 'gemini-4-neon-low'


def check(source, label, profile, local_allow, remote_allow):
    providers = [{'id': 'chatgpt', 'family': 'inference', 'routes': [
        {'name': 'chatgpt', 'profile': 'chatgpt', 'local_prefix': '/fixture/chatgpt/'},
    ]}]
    if profile is not None:
        providers.append({'id': 'agy-bin', 'family': 'inference', 'routes': [
            {'name': 'agy-bin', 'profile': profile, 'local_prefix': '/fixture/agy-bin/'},
        ], 'config': {'allowed_models': [remote_allow]}})
    discovery = json.dumps({'revision': 1, 'providers': providers}).encode()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def handle_request(self):
            authorized = self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']
            requests.append((self.command, self.path, authorized))
            if authorized and self.command == 'GET' and self.path == DISCOVERY:
                status, body = 200, discovery
            else:
                status, body = 403, b'{}'
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_CONNECT = handle_request

    with tempfile.TemporaryDirectory(prefix='a35-routefail-') as temp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(temp)
        binary = shutil.copy2(source, root / 'term-llm')
        origin = f'http://127.0.0.1:{server.server_port}'
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = origin
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'

        peer = Path(env['PATH']) / 'agy'
        # Record even --version or housekeeping, not just ACP methods.
        peer.write_text('#!/bin/sh\n: > "$0.launched"\nexit 1\n', encoding='utf-8')
        peer.chmod(0o700)
        config = root / 'config.yaml'
        config.write_text(f'''default_provider: agy-bin
providers:
  agy-bin:
    model: {MODEL}
    allowed_models: [{local_allow}]
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [agy-bin]
sessions:
  enabled: false
''', encoding='utf-8')
        config.chmod(0o600)
        env['TERM_LLM_CONFIG'] = str(config)

        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02})
        thread.start()
        try:
            result = subprocess.run(
                [binary, 'ask', '-p', f'agy-bin:{MODEL}', '--text', '--no-spinner',
                 '--no-search', '--tools', 'none', 'Synthetic route rejection fixture'],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
            )
        finally:
            server.shutdown()
            thread.join()

        assert result.returncode > 0, (label, 'expected a CLI error')
        assert not result.stdout.strip(), (label, 'published output from rejected route')
        assert result.stderr.strip(), (label, 'missing diagnostic')
        assert TOKEN.encode() not in result.stdout + result.stderr, (label, 'fixture auth leaked')
        assert not peer.with_suffix('.launched').exists(), (label, 'agy launched')
        if local_allow != MODEL:
            assert b'allowed_models' in result.stderr, (label, 'missing local policy diagnostic')
            assert not requests, (label, 'local policy rejection reached proxy')
        else:
            assert requests == [('GET', DISCOVERY, True)], (label, 'expected only scoped discovery')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    check(source, 'wrong profile', 'chatgpt', MODEL, MODEL)
    check(source, 'missing binding', None, MODEL, MODEL)
    check(source, 'remote denies locally allowed model', 'agy-bin', MODEL, OTHER)
    check(source, 'local denies remotely allowed model', 'agy-bin', OTHER, MODEL)
    print('OK: invalid ACP proxy routes and conflicting model policies cannot launch or fall back')
