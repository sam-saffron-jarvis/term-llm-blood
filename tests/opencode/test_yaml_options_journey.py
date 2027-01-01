#!/usr/bin/env python3
"""Standalone delegated OpenCode Go inference, read receipts, and print-only exec."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import token_hex
from shlex import quote
import shutil
import subprocess
import sys
from threading import Thread

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content
from opencode_fixture import answer, call, rcall, resp


PROVIDER = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
PUBLIC = '/catalog/api.json'
ARGS = {'path': 'observation.txt', 'start_line': 2, 'end_line': 2}
PIN = 'deepseek-v4.1-flash'


class Journey(Fixture):
    def __init__(self, source, *, protocol, models=False, tag=False, pin=False):
        super().__init__()
        self.source, self.protocol = source, protocol
        self.models, self.tag, self.pin = models, tag, pin
        self.model = PIN if pin else 'journey-' + token_hex(8)
        self.mount = '/scoped/' + token_hex(8)
        self.operation = self.mount + ('/responses' if protocol == 'responses' else '/chat/completions')
        self.call_id = 'call_' + token_hex(8)
        self.witness = 'line two café 雪 ' + token_hex(8)
        self.unrequested = 'line one ' + token_hex(8)
        self.prompt = 'Read just line two of observation.txt. Case ' + token_hex(8)
        self.answer = 'Confirmed the scoped read: ' + token_hex(8)
        self.scoped, self.public, self.bodies, self.replies = [], [], [], []

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + token_hex(32)
        self.tag_value = 'Lab-journey.1' if self.tag else ''
        self.bearer = self.token + ('.' + self.tag_value if self.tag else '')
        models = f'    models:\n      - {self.model}\n' if self.models else ''
        tag = f'  tag: {self.tag_value}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    model: {self.model}
{models}    allowed_models: [{self.model}]
    base_url: {self.provider_url}/inactive-direct
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [{PROVIDER}]
{tag}skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        isolated = root / 'bin'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(isolated), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        self.original = self.unrequested + '\n' + self.witness + '\n'
        self.note = self.workspace / ARGS['path']
        self.note.write_text(self.original, encoding='utf-8')
        self.only_cli()

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'provider SDK must be physically absent'

    @contextmanager
    def public_peer(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), self._handler(public=True)) as server:
            self.env['OPENCODE_CATALOG_BASE_URL'] = f'http://127.0.0.1:{server.server_port}/catalog'
            thread = Thread(target=server.serve_forever, args=(0.025,), daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def _handler(self, public=False):
        fx = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def reply(self, status, payload, mime='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def route(self):
                request = (self.command, self.path)
                (fx.public if public else fx.scoped).append(request)
                try:
                    if public:
                        assert request == ('GET', PUBLIC), 'not the public catalog operation'
                        private = {'authorization', 'cookie', 'proxy-authorization', 'x-api-key',
                                   'x-opencode-client', 'x-opencode-session'}
                        assert private.isdisjoint(k.lower() for k in self.headers), 'private headers reached public catalog'
                        assert fx.token not in str(self.headers)
                        npm = '@ai-sdk/openai' if fx.protocol == 'responses' else '@ai-sdk/openai-compatible'
                        doc = {PROVIDER: {'npm': npm, 'models': {fx.model: {
                            'id': fx.model, 'provider': {'npm': npm},
                        }}}}
                    else:
                        assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'bad scoped authorization'
                        assert 'Proxy-Authorization' not in self.headers
                        if request == ('GET', DISCOVERY):
                            doc = {'revision': 11, 'providers': [{
                                'id': PROVIDER, 'family': 'inference',
                                'config': {'allowed_models': [fx.model]},
                                'routes': [{'name': PROVIDER, 'profile': PROVIDER,
                                            'local_prefix': fx.mount + '/', 'websocket': False}],
                            }]}
                        elif request == ('GET', fx.mount + '/models'):
                            doc = {'data': [{'id': fx.model}, {'id': 'unapproved-' + fx.model}]}
                        else:
                            assert request == ('POST', fx.operation), 'not the discovered inference operation'
                            assert self.headers.get('X-OpenCode-Client') == 'term-llm'
                            session = self.headers.get('X-OpenCode-Session')
                            assert session, 'missing OpenCode session header'
                            assert self.headers.get_content_type() == 'application/json'
                            size = int(self.headers['Content-Length'])
                            assert 0 < size <= 1024 * 1024
                            body = json.loads(self.rfile.read(size))
                            assert body['model'] == fx.model and body['stream'] is True
                            assert fx.token not in json.dumps(body)
                            fx.bodies.append((session, body))
                            assert fx.replies, 'unexpected extra inference request'
                            self.reply(200, fx.wire(fx.replies.pop(0)), 'text/event-stream')
                            return
                    self.reply(200, json.dumps(doc).encode())
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.reply(403, b'{"error":"local fixture; no forwarding"}')

            do_GET = do_POST = do_HEAD = do_CONNECT = do_PUT = route

        return Handler

    def wire(self, rows):
        if self.protocol == 'responses':
            return ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in rows).encode()
        return (''.join(f'data: {json.dumps(row)}\n\n' for row in rows) + 'data: [DONE]\n\n').encode()

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=9)
        self.assert_clean()
        assert self.token not in result.stdout + result.stderr
        self.only_cli()
        return result

    def check_trace(self, count, *, listing=False):
        catalog = listing or not self.pin
        assert self.scoped == [('GET', DISCOVERY), *([('GET', self.mount + '/models')] if catalog else []),
                               *([('POST', self.operation)] * count)], self.scoped
        assert self.public == ([('GET', PUBLIC)] if catalog and not listing else []), self.public
        assert not self.replies and len(self.bodies) == count
        self.scoped.clear()
        self.public.clear()
        posts, self.bodies = self.bodies, []
        return posts

    def check_listing(self):
        listed = self.run('models', '-p', PROVIDER, '--json')
        assert listed.returncode == 0, (listed.returncode, listed.stderr)
        assert [row['id'] for row in json.loads(listed.stdout)] == [self.model]
        self.check_trace(0, listing=True)

    def check_read(self):
        if self.protocol == 'responses':
            completed, = rcall('read_file', ARGS, self.call_id)
            item, = completed['response']['output']
            tool = [{'type': 'response.output_item.added', 'output_index': 0,
                     'item': {**item, 'arguments': '', 'status': 'in_progress'}},
                    {'type': 'response.function_call_arguments.delta', 'output_index': 0,
                     'item_id': item['id'], 'delta': item['arguments']},
                    {'type': 'response.output_item.done', 'output_index': 0, 'item': item}, completed]
            final = resp(self.answer)
        else:
            tool = call('read_file', ARGS, self.call_id)
            final = answer(self.answer)
        self.replies.extend((tool, final))
        with watch_effect(self.note, opens=True) as touched:
            result = self.run('ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
                              '--approval', 'prompt', '--tools', 'read_file', self.prompt)
            effects = touched()
        assert result.returncode == 0 and result.stdout.strip() == self.answer, (
            result.returncode, result.stderr, self.scoped, self.public)
        assert effects and all(mask == 0x20 for mask in effects), 'expected a real read without write/replacement'
        assert self.note.read_text(encoding='utf-8') == self.original
        (session, initial), (follow_session, follow) = self.check_trace(2)
        assert session == follow_session, 'tool continuation changed proxy session'
        is_responses = self.protocol == 'responses'
        key = 'input' if is_responses else 'messages'
        for body in (initial, follow):
            tools = [spec if is_responses else spec['function'] for spec in body['tools']]
            assert [spec['name'] for spec in tools] == ['manage_workspace', 'read_file']
            assert [text_content(row) for row in body[key] if row.get('role') == 'user'] == [self.prompt]
        assert self.witness not in json.dumps(initial, ensure_ascii=False)
        assert self.unrequested not in json.dumps(follow)
        assert follow[key][:-2] == initial[key], 'continuation changed original messages'
        if is_responses:
            assert {'messages', 'previous_response_id'}.isdisjoint(follow) and follow['store'] is False
            call_item, result_item = follow[key][-2:]
            assert call_item['type'] == 'function_call' and call_item['call_id'] == self.call_id
            assert call_item['name'] == 'read_file' and json.loads(call_item['arguments']) == ARGS
            assert result_item['type'] == 'function_call_output' and result_item['call_id'] == self.call_id
            output = result_item['output']
        else:
            assert 'input' not in follow
            output = receipt(follow[key], self.call_id, 'read_file', ARGS)
        assert output.rstrip('\n') == '2: ' + self.witness

    def check_print_only(self):
        target = self.workspace / 'must-not-run'
        command = 'printf fixture > ' + quote(str(target))
        self.replies.append(call('suggest_commands', {'suggestions': [
            {'command': command, 'explanation': 'preview only', 'likelihood': 9},
        ]}))
        result = self.run('exec', '--print-only', '-n', '1', 'Suggest one synthetic marker command.')
        assert result.returncode == 0 and result.stdout == command + '\n', (result.returncode, result.stderr)
        assert not target.exists(), 'print-only executed the proposed command'
        (_, body), = self.check_trace(1)
        assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}
        assert [spec['function']['name'] for spec in body['tools']] == ['suggest_commands']


def check(source):
    for protocol, options in (
        ('chat', {'pin': True}),
        ('chat', {'models': True}),
        ('responses', {'tag': True}),
        ('chat', {'models': True, 'tag': True}),
    ):
        with Journey(source, protocol=protocol, **options) as fx, fx.public_peer():
            if fx.pin:
                fx.check_listing()
            fx.check_read()
            if fx.models and fx.tag:
                fx.check_print_only()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: standalone model listing, pinned and YAML-option read_file journeys, print-only exec (loopback)')
