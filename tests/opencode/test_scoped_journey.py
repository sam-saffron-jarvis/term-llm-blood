#!/usr/bin/env python3
"""One new model, four metadata protocols, four real read_file continuations."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from uuid import uuid4

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, call, gcall, gem, mcall, msg, rcall, resp


@contextmanager
def public_peer():
    # A deliberately unrelated origin. Record all requests, including any
    # attempt to follow the endpoint hint or to send inference here.
    class Metadata(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.server.seen.append((self.command, self.path, {
                k.lower(): v for k, v in self.headers.items()
            }))
            payload = json.dumps(self.server.document).encode()
            self.send_response(200 if self.path == '/meta/api.json' else 404)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_POST = do_GET

    with ThreadingHTTPServer(('127.0.0.1', 0), Metadata) as server:
        server.seen = []
        server.url = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=2)
            assert not thread.is_alive()


def receipt(family, body, call_id, expected):
    if family == 'chat':
        invoke, result = body['messages'][-2:]
        assert invoke['tool_calls'][0]['id'] == result['tool_call_id'] == call_id
        assert result['role'] == 'tool' and result['content'] == expected
    elif family == 'responses':
        invoke, result = body['input'][-2:]
        assert invoke['call_id'] == result['call_id'] == call_id
        assert result['type'] == 'function_call_output' and result['output'] == expected
    elif family == 'messages':
        invoke, result = [m['content'][0] for m in body['messages'][-2:]]
        assert invoke['id'] == result['tool_use_id'] == call_id
        assert result['type'] == 'tool_result' and result['content'] == expected
    else:
        invoke, result = [m['parts'][0] for m in body['contents'][-2:]]
        assert invoke['functionCall']['id'] == result['functionResponse']['id'] == call_id
        assert result['functionResponse']['response']['output'] == expected
        assert invoke['thoughtSignature'] == result['thoughtSignature'] == 'Zml4dHVyZQ=='


def journey(binary, model, family, hint, path, tool, finish):
    with OC(binary) as f, public_peer() as public:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env['PATH'] = str(f.binary.parent)
        f.env['OPENCODE_CATALOG_BASE_URL'] = '  ' + public.url + '/meta///  '
        f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: "{model}"
    allowed_models: ["{model}"]
    base_url: "{public.url}/unused-direct"
    api_key: "synthetic-unused-key"
    headers:
      X-Private-Fixture: "unused-value"
proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
''', encoding='utf-8')
        f.config.chmod(0o600)
        # Availability is case-insensitive but the merge key is the raw live ID.
        row = model.lower()
        f.catalog = {'data': [{'id': row, 'provider': {'endpoint': 'messages'}}]}
        public.document = {'opencode-go': {'npm': '@ai-sdk/google', 'models': {
            row: {'id': 'ignored', 'limit': {'output': 2048}, 'provider': {
                'endpoint': public.url + '/decoy/' + hint, 'npm': '@ai-sdk/openai'}},
            model: {'provider': {'npm': '@ai-sdk/anthropic'}},
        }}}
        prompt = 'Read one line from notes.txt. Request ' + uuid4().hex
        line = uuid4().hex
        (f.root / 'notes.txt').write_text(line + '\n', encoding='utf-8')
        args = {'path': 'notes.txt', 'start_line': 1, 'end_line': 1}
        ident = 'read_' + family
        opts = {'signature': 'Zml4dHVyZQ=='} if family == 'gemini' else {}
        f.turns = [tool('read_file', args, ident, **opts), finish('read completed')]
        result = f.run('ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
                       '--tools', 'read_file', '-p', 'opencode-go:' + model, prompt)
        assert result.returncode == 0 and result.stdout.strip() == 'read completed', (family, result)
        assert not f.turns and line not in result.stdout + result.stderr
        [(method, uri, headers)] = public.seen
        assert (method, uri) == ('GET', '/meta/api.json')
        assert not set(headers) - {'accept', 'host', 'accept-encoding', 'connection', 'user-agent'}
        assert 'term-llm' not in headers.get('user-agent', '').lower()
        for marker in (prompt, line, f.token, 'synthetic-unused-key', 'unused-value', model):
            assert marker not in json.dumps(public.seen)
        assert [(r['method'], r['path']) for r in f.requests] == [
            ('GET', '/_proxy/client/v2/providers'), ('GET', '/fixture/oc/models'),
            ('POST', '/fixture/oc/' + path), ('POST', '/fixture/oc/' + path)]
        for marker in ('synthetic-unused-key', 'unused-value'):
            assert marker not in json.dumps(f.requests)
        initial, replay = [r['body'] for r in f.posts]
        assert prompt in json.dumps(initial) and line not in json.dumps(initial)
        session = f.posts[0]['headers']['x-opencode-session']
        for post in f.posts:
            h, body = post['headers'], post['body']
            assert session and h['x-opencode-session'] == session
            assert h['x-opencode-client'] == 'term-llm'
            if family != 'gemini':
                assert body['model'] == model and body['stream'] is True
            if family == 'messages':
                assert body['max_tokens'] == 2048
            if family == 'responses':
                assert body['store'] is False
        receipt(family, replay, ident, '1: ' + line)


if __name__ == '__main__':
    binary = Path(sys.argv[1]).resolve(strict=True)
    model = 'Arbitrary-' + uuid4().hex + '/Lab:rev'
    journey(binary, model, 'chat', 'chat/completions', 'chat/completions', call, answer)
    journey(binary, model, 'responses', 'responses', 'responses', rcall, resp)
    journey(binary, model, 'messages', 'messages', 'messages/v1/messages', mcall, msg)
    segment = model.replace('/', '%2F')
    journey(binary, model, 'gemini', 'v1beta/models',
            f'gemini/models/{segment}:streamGenerateContent?alt=sse', gcall, gem)
    print('OK: four delegated protocols, isolated public hints, exact model and real read_file replay')
