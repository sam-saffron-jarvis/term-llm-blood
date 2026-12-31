"""Check Go-parity Gemini thinking requests without a provider SDK sibling."""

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
TOKEN = 'synthetic-fixture-token-1234'
DIRECT_KEY = 'synthetic-direct-gemini-key'
ANSWER = 'Delegated thinking fixture OK'
# Pinned Go: providers/gemini/{effort.go,provider.go,api.go}.
CASES = (
    ('gemini-3-flash-preview-high', 'gemini-3-flash-preview', 'thinkingLevel', 'HIGH'),
    ('gemini-2.5-flash', 'gemini-2.5-flash', 'thinkingBudget', 0),
)


def stream_path(model):
    return f'{MOUNT}models/{model}:streamGenerateContent?alt=sse'


def check(binary):
    requests = []
    discovery = {'revision': 1, 'providers': [{
        'id': 'gemini', 'family': 'inference', 'routes': [{
            'name': 'gemini', 'profile': 'gemini', 'local_prefix': MOUNT,
            'websocket': False,
        }],
    }]}
    event = {'candidates': [{
        'index': 0, 'finishReason': 'STOP',
        'content': {'role': 'model', 'parts': [{'text': ANSWER}]},
    }]}
    paths = {stream_path(model) for _, model, _, _ in CASES}

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def reply(self, status, kind, body):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def reject(self):
            self.reply(404, 'application/json', b'{}')

        def do_GET(self):
            requests.append((self.command, self.path, b''))
            if self.path == DISCOVERY:
                self.reply(200, 'application/json', json.dumps(discovery).encode())
            else:
                self.reject()

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            raw = self.rfile.read(length) if 0 < length <= 65536 else b''
            requests.append((self.command, self.path, raw))
            if self.path in paths and raw:
                self.reply(200, 'text/event-stream', b'data: ' + json.dumps(event).encode() + b'\n\n')
            else:
                self.reject()

        def do_CONNECT(self):
            requests.append((self.command, self.path, b''))
            self.reject()

    with tempfile.TemporaryDirectory(prefix='blood-a34-thinkask-') as tmp, \
            HTTPServer(('127.0.0.1', 0), Fixture) as server:
        root = Path(tmp)
        bindir = root / 'bin'
        bindir.mkdir()
        exe = bindir / 'term-llm'
        shutil.copy2(binary, exe)
        assert not exe.with_name('term-llm-provider-sdk').exists()
        base = f'http://127.0.0.1:{server.server_port}'
        env = dict(HOME=tmp, PATH=str(bindir), XDG_CONFIG_HOME=str(root / 'config'),
                   XDG_CACHE_HOME=str(root / 'cache'), XDG_DATA_HOME=str(root / 'data'),
                   XDG_STATE_HOME=str(root / 'state'), TMPDIR=tmp, LC_ALL='C.UTF-8',
                   TERM='dumb', TERM_LLM_SKIP_UPDATE_CHECK='1')
        # Route unexpected external requests to the rejecting loopback fixture.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = base
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = root / 'fixture.yaml'
        config.write_text(f'''default_provider: gemini
providers:
  gemini:
    type: gemini
    model: gemini-2.5-flash
    base_url: {base}/direct-trap
    api_key: {DIRECT_KEY}
proxy:
  url: {base}
  token: {TOKEN}
  providers: [gemini]
''', encoding='utf-8')
        config.chmod(0o600)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            for selected, model, key, value in CASES:
                start = len(requests)
                result = subprocess.run(
                    [str(exe), '--config', str(config), 'ask', '--no-session', '--text',
                     '--no-spinner', '--tools', 'none', '--no-search', '--max-output-tokens=99',
                     '-p', f'gemini:{selected}', 'Synthetic Gemini thinking prompt'],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                )
                output = result.stdout + result.stderr
                assert all(item.encode() not in output for item in (TOKEN, DIRECT_KEY)), 'fixture auth leaked'
                assert result.returncode == 0, f'{selected}: delegated ask failed (exit {result.returncode})'
                assert result.stdout.strip() == ANSWER.encode(), f'{selected}: wrong streamed answer'
                case_requests = requests[start:]
                assert [(method, path) for method, path, _ in case_requests] == [
                    ('GET', DISCOVERY), ('POST', stream_path(model)),
                ], f'{selected}: expected exactly discovery and one native request for the base model'
                body = json.loads(case_requests[1][2])
                assert 'model' not in body, f'{selected}: Gemini selects the model in the URL'
                generation = body.get('generationConfig', {})
                assert generation.get('maxOutputTokens') == 99, f'{selected}: output limit lost'
                thinking = generation.get('thinkingConfig')
                assert thinking == {key: value} and type(thinking[key]) is type(value), (
                    f'{selected}: wrong Gemini thinking configuration')
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: SDK-free delegated Gemini thinking-level alias and zero thinking budget')
