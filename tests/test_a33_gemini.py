"""Exercise delegated Gemini SSE through a binary with no provider SDK sibling."""

import http.server
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = 'gemini'
MODEL = 'gemini-2.5-flash'
TOKEN = 'synthetic-fixture-token-1234'
DIRECT_KEY = 'synthetic-direct-gemini-key'
PROMPT = 'Synthetic Gemini user prompt'
SYSTEM = 'Synthetic Gemini system instruction'
DISCOVERY = '/_proxy/client/v2/providers'
PREFIX = f'/fixture/{NAME}/'
STREAM = f'{PREFIX}models/{MODEL}:streamGenerateContent?alt=sse'
DELTAS = ('Delegated ', 'Gemini OK')


def sse_frame(text, terminal):
    candidate = {'index': 0, 'content': {'role': 'model', 'parts': [{'text': text}]}}
    if terminal:
        candidate['finishReason'] = 'STOP'
    return b'data: ' + json.dumps({'candidates': [candidate]}).encode() + b'\n\n'


def check(binary):
    requests = []
    discovery = {'revision': 1, 'providers': [
        {'id': NAME, 'family': 'inference', 'routes': [
            {'name': NAME, 'profile': NAME, 'local_prefix': PREFIX, 'websocket': False},
        ]},
    ]}

    class Fixture(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def reply(self, status, kind, *chunks):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(sum(map(len, chunks))))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()

        def do_GET(self):
            requests.append((self.command, self.path, self.headers, b''))
            if self.path == DISCOVERY:
                self.reply(200, 'application/json', json.dumps(discovery).encode())
            else:
                self.reply(404, 'application/json', b'{}')

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            requests.append((self.command, self.path, self.headers, raw))
            if self.path == STREAM:
                self.reply(200, 'text/event-stream', sse_frame(DELTAS[0], False),
                           sse_frame(DELTAS[1], True))
            else:
                self.reply(404, 'application/json', b'{}')

    with tempfile.TemporaryDirectory(prefix='blood-a33-gemini-') as tmp, \
            http.server.HTTPServer(('127.0.0.1', 0), Fixture) as server:
        root = Path(tmp)
        bindir = root / 'bin'
        bindir.mkdir()
        exe = bindir / 'term-llm'
        shutil.copy2(binary, exe)
        assert not exe.with_name('term-llm-provider-sdk').exists()
        config = root / 'fixture.yaml'
        base = f'http://127.0.0.1:{server.server_port}'
        config.write_text(f'''default_provider: {NAME}
providers:
  {NAME}:
    type: {NAME}
    model: {MODEL}
    base_url: {base}/direct-trap
    api_key: {DIRECT_KEY}
    headers:
      X-Fixture-Direct: direct-only
proxy:
  url: {base}
  token: {TOKEN}
  providers: [{NAME}]
''', encoding='utf-8')
        env = dict(HOME=str(root), PATH=str(bindir), XDG_CONFIG_HOME=str(root / 'config'),
                   XDG_CACHE_HOME=str(root / 'cache'), XDG_DATA_HOME=str(root / 'data'),
                   XDG_STATE_HOME=str(root / 'state'), TMPDIR=str(root), LC_ALL='C.UTF-8',
                   TERM='dumb', TERM_LLM_SKIP_UPDATE_CHECK='1')
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            result = subprocess.run(
                [str(exe), '--config', str(config), 'ask', '--no-session', '--text',
                 '--no-spinner', '--tools', 'none', '--no-search', '-p', f'{NAME}:{MODEL}',
                 '--system-message', SYSTEM, PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
            )
        finally:
            server.shutdown()
            thread.join()

    output = result.stdout + result.stderr
    assert all(secret.encode() not in output for secret in (TOKEN, DIRECT_KEY)), 'fixture auth leaked'
    assert result.returncode == 0, f'SDK-free Gemini ask failed (exit {result.returncode})'
    assert result.stdout.strip() == ''.join(DELTAS).encode(), 'wrong streamed text'
    assert [(method, path) for method, path, _, _ in requests] == [
        ('GET', DISCOVERY), ('POST', STREAM),
    ], 'expected exactly discovery and native Gemini SSE, with no direct fallback'

    _, _, discovery_headers, _ = requests[0]
    _, _, stream_headers, raw = requests[1]
    assert discovery_headers.get_all('Authorization') == [f'Bearer {TOKEN}']
    assert 'x-goog-api-key' not in discovery_headers
    assert stream_headers.get_all('x-goog-api-key') == [TOKEN]
    assert 'Authorization' not in stream_headers and 'x-api-key' not in stream_headers
    assert stream_headers.get_content_type() == 'application/json'
    assert 'text/event-stream' in stream_headers.get('Accept', '')
    assert all('X-Fixture-Direct' not in headers for headers in (discovery_headers, stream_headers))
    assert DIRECT_KEY.encode() not in raw and TOKEN.encode() not in raw

    body = json.loads(raw)
    assert {'model', 'messages', 'stream', 'tools'}.isdisjoint(body)
    contents = body['contents']
    assert [item['role'] for item in contents] == ['user']
    user_text = ''.join(part['text'] for part in contents[0]['parts'])
    system_text = ''.join(part['text'] for part in body['systemInstruction']['parts'])
    assert PROMPT in user_text and SYSTEM not in user_text
    assert SYSTEM in system_text and PROMPT not in system_text


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: delegated Gemini native SSE, payload and scoped auth without SDK')
