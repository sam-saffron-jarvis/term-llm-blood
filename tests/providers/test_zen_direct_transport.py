#!/usr/bin/env python3
"""Test direct Zen's custom-root Chat Completions request on an isolated CLI."""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT_PATH = '/fixture/tenant/zen/v1'
MODEL = 'deepseek-v4-flash'
CONFIG_KEY = 'synthetic-b8c-explicit-zen'
ENV_KEY = 'synthetic-b8c-environment-zen'
HEADER = 'synthetic-b8c-gateway'
PROMPT = 'Check direct Zen transport.'
PARTS = ('Native Zen ', 'streamed response.')


def sse(model):
    for delta, reason in (({'role': 'assistant', 'content': PARTS[0]}, None),
                          ({'content': PARTS[1]}, None), ({}, 'stop')):
        chunk = {'id': 'chatcmpl-fixture', 'object': 'chat.completion.chunk', 'model': model,
                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': reason}]}
        yield f'data: {json.dumps(chunk)}\n\n'.encode()
    yield b'data: [DONE]\n\n'


def check(source):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def respond(self, code, content_type, parts):
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(sum(map(len, parts))))
            self.end_headers()
            for part in parts:
                self.wfile.write(part)
                self.wfile.flush()

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(length) if 0 < length <= 65536 else b''
            requests.append((self.command, self.path, self.headers, body))
            if self.path != f'{ROOT_PATH}/chat/completions':
                self.respond(404, 'application/json', [b'{}'])
                return
            self.respond(200, 'text/event-stream', list(sse(expected_model)))

        def do_GET(self):
            requests.append((self.command, self.path, self.headers, b''))
            self.respond(404, 'application/json', [b'{}'])

        do_CONNECT = do_GET

    with tempfile.TemporaryDirectory(prefix='b8c-wire-', dir='/tmp') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        binary = standalone / 'term-llm'
        shutil.copy2(source, binary)
        assert list(standalone.iterdir()) == [binary]
        env = dict(TERM='dumb', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1',
                   TERM_LLM_OFFLINE='1', ZEN_API_KEY=ENV_KEY, NO_PROXY='127.0.0.1',
                   no_proxy='127.0.0.1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME',
                    'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        workspace = root / 'workspace'
        workspace.mkdir(mode=0o700)
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        origin = f'http://127.0.0.1:{server.server_port}'
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = origin  # Non-forwarding sink for stray requests.
        thread = threading.Thread(target=server.serve_forever, args=(0.025,))
        thread.start()
        try:
            for configured, expected, selected, expected_model in (
                    (True, CONFIG_KEY, MODEL, MODEL), (False, ENV_KEY, MODEL, MODEL),
                    (True, CONFIG_KEY, 'BiG PiCkLe', 'big-pickle'),
                    (True, CONFIG_KEY, 'BİGPİCKLE', 'big-pickle')):
                requests.clear()
                key_line = f'    api_key: {CONFIG_KEY}\n' if configured else ''
                config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    base_url: {origin}{ROOT_PATH}/
    model: "{selected}"
    allowed_models: [{expected_model}]
{key_line}    headers:
      X-Fixture-Gateway: ' {HEADER} '
''', encoding='utf-8')
                config.chmod(0o600)
                result = subprocess.run(
                    [str(binary), 'ask', '--text',
                     '--no-search', '--no-session', '--tools', 'none', '-p', 'zen', PROMPT],
                    cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
                )
                assert result.returncode == 0, f'direct ask exited {result.returncode}'
                assert result.stdout == (''.join(PARTS) + '\n').encode(), 'unexpected response text'
                assert [(method, path) for method, path, _, _ in requests] == [
                    ('POST', f'{ROOT_PATH}/chat/completions')], 'unexpected request sequence'
                _, _, headers, raw = requests[0]
                assert headers.get_all('Authorization') == [f'Bearer {expected}'], 'unexpected bearer'
                assert headers.get_all('X-Fixture-Gateway') == [HEADER], 'missing validated header'
                assert headers.get_content_type() == 'application/json', 'unexpected request media type'
                for name in ('Proxy-Authorization', 'X-Opencode-Client', 'X-Opencode-Session'):
                    assert headers.get(name) is None, f'direct Zen sent {name}'
                for value in (CONFIG_KEY, ENV_KEY, HEADER):
                    assert value.encode() not in result.stdout + result.stderr + raw, 'auth material leaked'
                body = json.loads(raw)
                assert body.get('model') == expected_model and body.get('stream') is True, 'wrong chat envelope'
                assert body.get('stream_options') == {'include_usage': True}, 'usage not requested'
                assert not body.get('tools') and 'input' not in body, 'unexpected inference request fields'
                assert [m['content'] for m in body['messages'] if m['role'] == 'user'] == [PROMPT]
        finally:
            server.shutdown()
            thread.join(timeout=3)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: standalone Zen streamed with a custom root, literal headers and both key sources')
