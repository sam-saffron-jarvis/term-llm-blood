#!/usr/bin/env python3
"""SDK-free delegated chat for xai, nearai, sambanova, and obscurify."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


PROVIDERS = ('xai', 'nearai', 'sambanova', 'obscurify')
DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-fixture-token-1234'
DIRECT_KEY = 'a33-xai-synthetic-direct-key'
DIRECT_HEADER = 'a33-xai-synthetic-direct-header'
SYSTEM = 'Use the exact fixture wording.'
PROMPT = 'Can you relay “hello” through this fixture?'
REPLY = ('Native ', 'proxy reply.')


def check(binary, work, name):
    mount = f'/fixture/{name}/'
    chat = mount + 'chat/completions'
    model = f'fixture-{name}-model'
    discovery = {'revision': 1, 'providers': [{
        'id': name,
        'family': 'inference',
        'routes': [{'name': name, 'profile': name, 'local_prefix': mount, 'websocket': False}],
    }]}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, status, content_type, body):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def record(self, body=None):
            headers = {key.lower(): value for key, value in self.headers.items()}
            requests.append((self.command, self.path, headers, body))
            if headers.get('authorization') != 'Bearer ' + TOKEN:
                self.send(401, 'application/json', b'{"error":"missing proxy authorization"}')
                return False
            return True

        def do_GET(self):
            if self.record():
                if self.path == DISCOVERY:
                    self.send(200, 'application/json', json.dumps(discovery).encode())
                else:
                    self.send(404, 'application/json', b'{"error":"unexpected GET path"}')

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
            except ValueError:
                body = None
            if not self.record(body):
                return
            if self.path != chat or not isinstance(body, dict):
                self.send(400, 'application/json', b'{"error":"unexpected chat request"}')
                return
            deltas = [{'role': 'assistant', 'content': REPLY[0]}, {'content': REPLY[1]}, {}]
            events = [
                {'id': 'chatcmpl-a33-fixture', 'object': 'chat.completion.chunk', 'model': model,
                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
                for delta, finish in zip(deltas, (None, None, 'stop'))
            ]
            sse = ''.join(f'data: {json.dumps(event)}\n\n' for event in events)
            self.send(200, 'text/event-stream', (sse + 'data: [DONE]\n\n').encode())

    work.mkdir()
    env = {'PATH': str(binary.parent), 'LANG': 'C.UTF-8', 'TERM': 'dumb', 'NO_COLOR': '1',
           'TERM_LLM_SKIP_UPDATE_CHECK': '1'}
    for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
        directory = work / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir()
    env['TERM_LLM_CONFIG'] = str(config)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        # Sink any accidental external HTTP fallback at the non-forwarding fixture.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config.write_text(
            f'default_provider: {name}\n'
            f'providers:\n  {name}:\n    enabled: true\n    model: {model}\n'
            f'    base_url: "{url}/blocked-direct"\n    api_key: "{DIRECT_KEY}"\n'
            f'    headers:\n      X-Fixture-Direct: "{DIRECT_HEADER}"\n'
            f'proxy:\n  url: "{url}"\n  token: "{TOKEN}"\n  providers: [{name}]\n'
            'sessions:\n  enabled: false\n',
            encoding='utf-8',
        )
        config.chmod(0o600)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), 'ask', '--text', '--no-spinner', '--no-search',
                 '--system-message', SYSTEM, '-p', f'{name}:{model}', PROMPT],
                cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding='utf-8', timeout=20,
            )
        finally:
            server.shutdown()
            thread.join()

    # Check routing first so regressions identify whether discovery or chat was reached.
    transcript = [(method, path) for method, path, _, _ in requests]
    assert transcript == [('GET', DISCOVERY), ('POST', chat)], (name, transcript)
    assert result.returncode == 0, (name, 'ask exit status', result.returncode)
    assert result.stderr == '', (name, 'unexpected stderr')
    assert result.stdout.strip() == ''.join(REPLY), (name, 'streamed reply mismatch')
    for _, _, headers, body in requests:
        assert headers.get('authorization') == 'Bearer ' + TOKEN, (name, 'proxy authorization')
        assert 'x-fixture-direct' not in headers, (name, 'direct provider header forwarded')
        raw = json.dumps([headers, body])
        assert DIRECT_KEY not in raw and DIRECT_HEADER not in raw, (name, 'direct credentials forwarded')
    assert 'x-term-llm-proxy-app' not in requests[0][2], (name, 'unexpected discovery attribution')
    _, _, headers, body = requests[-1]
    assert headers.get('content-type', '').split(';')[0] == 'application/json', (name, 'chat content type')
    assert headers.get('x-term-llm-proxy-app') == 'term-llm', (name, 'proxy attribution')
    assert isinstance(body, dict), (name, 'expected chat object')
    assert body.get('model') == model and body.get('stream') is True, (name, 'model or stream setting')
    expected = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': PROMPT}]
    assert body.get('messages') == expected, (name, 'outbound message transcript mismatch')


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /abs/path/to/term-llm')
    with tempfile.TemporaryDirectory(prefix='term-llm-a33-xai-') as tmp:
        root = Path(tmp).resolve()
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        binary = bin_dir / 'term-llm'
        shutil.copy2(sys.argv[1], binary)
        for name in PROVIDERS:
            check(binary, root / name, name)
    print('OK: xai, nearai, sambanova, and obscurify delegated chat work without the SDK')


if __name__ == '__main__':
    main()
