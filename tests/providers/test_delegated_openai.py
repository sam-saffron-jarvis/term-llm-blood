#!/usr/bin/env python3
"""Verify native delegated OpenAI Responses over a synthetic loopback proxy.

Run with: python3 -B tests/providers/test_delegated_openai.py /absolute/path/to/term-llm
"""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/openai/'
RESPONSES = MOUNT + 'responses'
TOKEN = 'synthetic-fixture-token-1234'
MODEL = 'gpt-4.1'
PROMPT = 'Synthetic Responses prompt.'
PARTS = ('Native delegated ', 'Responses reply.')
ANSWER = ''.join(PARTS)


def sse(event):
    return f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'.encode()


def check(source):
    requests = []
    discovery = {'revision': 1, 'providers': [{
        'id': 'openai', 'family': 'inference',
        'routes': [{'name': 'openai', 'profile': 'openai',
                    'local_prefix': MOUNT, 'websocket': False}],
    }]}
    output = {'type': 'message', 'id': 'msg_fixture', 'role': 'assistant',
              'status': 'completed', 'content': [{'type': 'output_text', 'text': ANSWER}]}
    events = [dict(type='response.output_text.delta', item_id=output['id'],
                   output_index=0, content_index=0, delta=part) for part in PARTS]
    events.append({'type': 'response.completed', 'response': {
        'id': 'resp_fixture', 'status': 'completed', 'output': [output],
        'usage': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 5},
    }})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, content_type, chunks):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(sum(map(len, chunks))))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()

        def handle_request(self, body):
            requests.append((self.command, self.path, self.headers, body))
            if self.headers.get_all('Authorization') != [f'Bearer {TOKEN}']:
                self.reply(401, 'application/json', [b'{}'])
            elif (self.command, self.path) == ('GET', DISCOVERY):
                self.reply(200, 'application/json', [json.dumps(discovery).encode()])
            elif (self.command, self.path) == ('POST', RESPONSES):
                self.reply(200, 'text/event-stream', list(map(sse, events)))
            else:
                self.reply(404, 'application/json', [b'{}'])

        def do_GET(self):
            self.handle_request(b'')

        def do_POST(self):
            self.handle_request(self.rfile.read(int(self.headers.get('Content-Length', '0'))))

    with tempfile.TemporaryDirectory(prefix='blood-a33-openai-') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        binary = root / 'term-llm'
        shutil.copy2(source, binary)  # No SDK sibling or SDK on PATH.
        home, empty_path = root / 'home', root / 'path'
        home.mkdir()
        empty_path.mkdir()
        env = dict(HOME=str(home), PATH=str(empty_path), TERM='dumb', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1', XDG_RUNTIME_DIR=str(root))
        for kind in ('CACHE', 'CONFIG', 'DATA', 'STATE'):
            env[f'XDG_{kind}_HOME'] = str(home / kind.lower())
        url = f'http://127.0.0.1:{server.server_port}'
        config = root / 'fixture.yaml'
        config.write_text(f'''default_provider: openai
providers:
  openai:
    type: openai
    model: {MODEL}
    base_url: {url}/direct-should-not-be-used
proxy:
  url: {url}
  token: {TOKEN}
  providers: [openai]
''', encoding='utf-8')
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            result = subprocess.run(
                [str(binary), '--config', str(config), 'ask', '--text', '--no-spinner',
                 '--no-search', '--tools', 'none', '-p', f'openai:{MODEL}', PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            )
        finally:
            server.shutdown()
            thread.join()

    assert TOKEN.encode() not in result.stdout + result.stderr, 'proxy token in CLI output'
    assert [(m, p) for m, p, _, _ in requests] == [('GET', DISCOVERY), ('POST', RESPONSES)]
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert result.stdout.decode().strip() == ANSWER, result.stdout
    _, _, headers, raw = requests[1]
    assert headers.get_content_type() == 'application/json'
    assert TOKEN.encode() not in raw, 'proxy token in request body'
    body = json.loads(raw)
    assert body['model'] == MODEL and body['stream'] is True
    assert 'messages' not in body and isinstance(body['input'], list)
    user = [item['content'] for item in body['input'] if item.get('role') == 'user']
    assert user == [PROMPT] or user == [[{'type': 'input_text', 'text': PROMPT}]], user


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: delegated OpenAI Responses discovery, HTTP wire and streamed reply without SDK')
