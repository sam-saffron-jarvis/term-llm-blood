#!/usr/bin/env python3
"""SDK-free delegated Zen streaming: pass the absolute path to term-llm."""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/custom-zen/'
CHAT = MOUNT + 'chat/completions'
TOKEN = 'synthetic-a34-zen-proxy-token'
DIRECT_KEY = 'synthetic-a34-zen-direct-key'
PROMPT = 'Synthetic Zen streaming prompt.'
PARTS = ('Delegated Zen ', 'streamed reply.')
CASES = (('bigpickle', 'big-pickle'), ('deepseek-v4-flash', 'deepseek-v4-flash'))


def stream(model):
    deltas = [{'role': 'assistant', 'content': PARTS[0]}, {'content': PARTS[1]}, {}]
    for delta, finish in zip(deltas, (None, None, 'stop')):
        chunk = {'id': 'chatcmpl-zen-fixture', 'object': 'chat.completion.chunk',
                 'model': model, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        yield f'data: {json.dumps(chunk)}\n\n'.encode()
    yield b'data: [DONE]\n\n'


def check(source):
    requests = []
    allowed = [model for _, model in CASES]
    discovery = {'revision': 1, 'providers': [{
        'id': 'zen', 'family': 'inference', 'config': {'allowed_models': allowed},
        'routes': [{'name': 'zen', 'profile': 'zen', 'local_prefix': MOUNT}],
    }]}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status, content_type, *chunks):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(sum(map(len, chunks))))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()

        def accept(self, path, body=b''):
            requests.append((self.command, self.path, self.headers, body))
            if self.path == path and self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']:
                return True
            self.reply(403, 'application/json', b'{}')
            return False

        def do_GET(self):
            if self.accept(DISCOVERY):
                self.reply(200, 'application/json', json.dumps(discovery).encode())

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            raw = self.rfile.read(length) if 0 < length <= 65536 else b''
            if not self.accept(CHAT, raw):
                return
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            if not isinstance(body, dict) or body.get('model') not in allowed:
                self.reply(400, 'application/json', b'{}')
                return
            self.reply(200, 'text/event-stream', *stream(body['model']))

        def do_CONNECT(self):
            requests.append((self.command, self.path, self.headers, b''))
            self.reply(403, 'application/json', b'{}')

    with tempfile.TemporaryDirectory(prefix='a34-zenchat-') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        binary = root / 'term-llm'
        shutil.copy2(source, binary)  # No provider SDK sibling or PATH entry.
        url = f'http://127.0.0.1:{server.server_port}'
        config = root / 'fixture.yaml'
        config.write_text(f'''default_provider: zen
providers:
  zen:
    model: {allowed[1]}
    allowed_models: {json.dumps(allowed)}
    base_url: {url}/blocked-direct
    api_key: {DIRECT_KEY}
proxy:
  url: {url}
  token: {TOKEN}
  providers: [zen]
''', encoding='utf-8')
        config.chmod(0o600)
        env = dict(TERM='dumb', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME',
                    'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        # Any accidental external HTTP(S) request hits this non-forwarding sink.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'

        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            for selector, model in CASES:
                requests.clear()
                result = subprocess.run(
                    [str(binary), '--config', str(config), 'ask', '--text', '--no-spinner',
                     '--no-search', '--no-session', '--tools', 'none', '-p', f'zen:{selector}', PROMPT],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                )
                assert result.returncode == 0, f'{selector}: ask exited {result.returncode}'
                assert result.stdout == (''.join(PARTS) + '\n').encode(), f'{selector}: wrong reply'
                assert [(m, p) for m, p, _, _ in requests] == [('GET', DISCOVERY), ('POST', CHAT)], (
                    f'{selector}: unexpected request sequence'
                )
                for _, _, headers, raw in requests:
                    assert headers.get_all('Authorization') == [f'Bearer {TOKEN}'], 'wrong proxy auth'
                    assert DIRECT_KEY not in str(headers) and DIRECT_KEY.encode() not in raw
                    assert TOKEN.encode() not in raw, 'proxy token in request body'
                _, _, headers, raw = requests[1]
                assert headers.get_content_type() == 'application/json', 'wrong request content type'
                body = json.loads(raw)
                assert body.get('model') == model, f'{selector}: wrong wire model'
                assert body.get('stream') is True and 'input' not in body, 'not streaming Chat Completions'
                assert [m['content'] for m in body['messages'] if m['role'] == 'user'] == [PROMPT]
                for secret in (TOKEN, DIRECT_KEY):
                    assert secret.encode() not in result.stdout + result.stderr, 'credential in CLI output'
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: SDK-free Zen streamed a normalized alias and a plain model through discovery')
