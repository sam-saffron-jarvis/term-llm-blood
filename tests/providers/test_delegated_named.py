#!/usr/bin/env python3
"""Delegate named OpenAI-compatible and vLLM chat/models without an SDK sibling.

Run: python3 -B tests/providers/test_delegated_named.py /absolute/path/to/term-llm
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-fixture-token-1234'
DIRECT_KEY = 'synthetic-local-provider-key-not-for-proxy'
DIRECT_HEADER = 'synthetic-local-provider-header-not-for-proxy'
PROMPT = 'Hello from the isolated delegated provider fixture.'
CASES = (
    ('lab-models', 'openai_compatible', 'openai-compatible', 'lab-chat', '/fixture/lab/named/'),
    ('vllm', 'vllm', 'vllm', 'vllm', '/fixture/team/vllm/'),
)


def discovery_document(selected):
    # Go selects by provider ID, not route name or discovery order.
    ordered = sorted(CASES, key=lambda case: case[0] == selected)
    return {
        'revision': 1,
        'providers': [
            {'id': name, 'family': 'inference', 'routes': [
                {'name': route, 'profile': profile, 'local_prefix': mount, 'websocket': False},
            ]}
            for name, _, profile, route, mount in ordered
        ],
    }


def sse_reply(model, name):
    chunks = [({'role': 'assistant'}, None), ({'content': name}, None),
              ({'content': ' delegated reply'}, None), ({}, 'stop')]
    events = [
        {'id': 'chatcmpl-a33', 'object': 'chat.completion.chunk', 'created': 1,
         'model': model, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        for delta, finish in chunks
    ]
    return (''.join(f'data: {json.dumps(event)}\n\n' for event in events) + 'data: [DONE]\n\n').encode()


def check(binary, root, case):
    name, kind, _, _, mount = case
    work = root / name
    work.mkdir()
    model = f'fixture/{name}'
    chat = mount + 'chat/completions'
    models = mount + 'models'
    records = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.respond()

        def do_POST(self):
            self.respond()

        def do_CONNECT(self):
            self.respond()

        def respond(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            records.append((self.command, self.path, self.headers, body))
            target = self.command, self.path
            content_type = 'application/json'
            if self.headers.get('Authorization') != f'Bearer {TOKEN}':
                status, payload = 401, b'{"error":"fixture authorization missing"}'
            elif target == ('GET', DISCOVERY):
                status, payload = 200, json.dumps(discovery_document(name)).encode()
            elif target == ('GET', models):
                status, payload = 200, json.dumps({'object': 'list', 'data': [{'id': model}]}).encode()
            elif target == ('POST', chat):
                status, payload = 200, sse_reply(model, name)
                content_type = 'text/event-stream'
            else:
                status, payload = 404, b'{"error":"unexpected fixture request"}'
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        config = work / 'config.yaml'
        config.write_text(f'''default_provider: {name}
providers:
  {name}:
    type: {kind}
    model: fixture/configured-default
    base_url: {origin}/direct-must-not-run
    api_key: {DIRECT_KEY}
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{name}]
''', encoding='utf-8')
        env = {'PATH': str(binary.parent), 'TERM': 'dumb', 'NO_COLOR': '1',
               'TERM_LLM_SKIP_UPDATE_CHECK': '1', 'LC_ALL': 'C.UTF-8'}
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
                    'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
            directory = work / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        # Any attempted non-loopback HTTP fallback goes to the fixture, not a service.
        for key in ('http_proxy', 'https_proxy', 'all_proxy'):
            env[key] = env[key.upper()] = origin
        env['no_proxy'] = env['NO_PROXY'] = '127.0.0.1'

        def run(*args):
            result = subprocess.run([str(binary), '--config', str(config), *args],
                                    cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=15)
            diagnostics = result.stdout + result.stderr
            for value in (TOKEN, DIRECT_KEY, DIRECT_HEADER):
                assert value not in diagnostics, 'fixture credential leaked to output'
            assert result.returncode == 0, (name, args[0], result.returncode, result.stderr[:500])
            return result.stdout

        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            answer = run('ask', '--no-session', '--text', '--no-spinner', '-p', f'{name}:{model}', PROMPT)
            assert answer.strip() == f'{name} delegated reply', answer
            listed = run('models', '-p', name, '--json')
            assert [row['id'] for row in json.loads(listed)] == [model], listed
        finally:
            server.shutdown()
            thread.join(timeout=5)

    paths = [(method, path) for method, path, _, _ in records]
    assert paths == [('GET', DISCOVERY), ('POST', chat), ('GET', DISCOVERY), ('GET', models)], paths
    for _, _, headers, raw in records:
        assert headers.get_all('Authorization') == [f'Bearer {TOKEN}'], 'wrong proxy authorization'
        assert 'X-Fixture-Direct' not in headers, 'direct provider header reached proxy'
        for value in (DIRECT_KEY, DIRECT_HEADER):
            assert not any(value in header for header in headers.values()), 'direct credential reached proxy'
        for value in (TOKEN, DIRECT_KEY, DIRECT_HEADER):
            assert value.encode() not in raw, 'fixture credential reached proxy body'
    _, _, headers, raw = records[1]
    assert headers.get_content_type() == 'application/json'
    body = json.loads(raw)
    assert body['model'] == model and body['stream'] is True
    assert any(message.get('role') == 'user' and message.get('content') == PROMPT
               for message in body['messages']), 'original user message missing from proxy request'


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with tempfile.TemporaryDirectory(prefix='a33-named-') as directory:
        root = Path(directory).resolve()
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        binary = bin_dir / 'term-llm'
        shutil.copy2(sys.argv[1], binary)
        for case in CASES:
            check(binary, root, case)
    print('OK: named OpenAI-compatible and vLLM delegate chat and models without the SDK')


if __name__ == '__main__':
    main()
