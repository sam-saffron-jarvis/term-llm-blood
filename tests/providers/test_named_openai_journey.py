#!/usr/bin/env python3
"""Exercise named delegated OpenAI Responses from a CLI-only physical copy.

All credentials, files and upstream replies are synthetic; loopback is not
certification of a live service. Run with an absolute path to the candidate.
"""

import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp
from test_grok_journey import FixtureHandler, egress_sink

DISCOVERY = '/_proxy/client/v2/providers'
DEFAULT = 'writing-desk'
OTHER = 'research-desk'
ARGS = {'path': 'journey-note.txt', 'start_line': 2, 'end_line': 2}


class ResponsesJourney(Fixture):
    def __init__(self, source, sink, *, tool):
        super().__init__()
        self.source, self.sink, self.tool = source, sink, tool
        nonce = token_hex(8)
        self.selected = OTHER if tool else DEFAULT
        self.tag = 'research.read_lane' if tool else ''
        self.mounts = {key: f'/delegate/{nonce}/{key}/' for key in ('openai', DEFAULT, OTHER)}
        self.models = {key: f'lab-{key}-{nonce}' for key in self.mounts}
        self.model = self.models[self.selected]
        self.direct_key = 'synthetic-local-key-' + token_hex(16)
        self.prompt = ('Read only line two of ' + ARGS['path'] if tool else 'Reply without tools') + '. ' + nonce
        self.answer = f'Scoped stream finished — café 雪 {nonce}'
        self.outside = f'Not part of the requested slice {nonce}'
        self.witness = 'Observed only by read_file: 雪 ' + token_hex(16)
        self.call_id = 'call_journey_' + nonce
        self.trace, self.bodies = [], []

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + token_hex(32)
        self.bearer = 'Bearer ' + self.token + ('.' + self.tag if self.tag else '')
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.only_cli()
        self.env.update(PATH=str(bindir), NO_COLOR='1', TERM='xterm-256color',
                        NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        # Decoys of the same provider type use distinct allowlists and models.
        entries = ''.join(f'''  {key}:
    type: openai
    model: {model}
    allowed_models: [{model}]
    base_url: "{self.provider_url}/direct-trap/{key}"
    api_key: "{self.direct_key}"
    use_previous_response_id: false
''' for key, model in self.models.items())
        tag = f'  tag: {self.tag}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {DEFAULT}
provider_discovery: config
providers:
{entries}proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{DEFAULT}, {OTHER}]
{tag}skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / ARGS['path']
        self.original = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.original, encoding='utf-8')

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK helper must be physically absent'

    @property
    def operation(self):
        return self.mounts[self.selected] + 'responses'

    def discovery(self):
        return {'revision': 1, 'providers': [
            {'id': key, 'family': 'inference',
             'config': {'type': 'openai', 'allowed_models': [self.models[key]]},
             'routes': [{'name': key + '-mount' if key != 'openai' else key, 'profile': 'openai',
                         'local_prefix': mount, 'websocket': False}]}
            for key, mount in self.mounts.items()]}

    def validate_body(self, body, index):
        assert body['model'] == self.model and body['stream'] is True, 'wrong model or streaming mode'
        assert body.get('store') is False, 'standalone stateless route must explicitly disable storage'
        assert {'messages', 'previous_response_id'}.isdisjoint(body), 'wrong protocol or persisted continuation'
        [user] = [row['content'] for row in body['input'] if row.get('role') == 'user']
        prompt = user if isinstance(user, str) else ''.join(part['text'] for part in user)
        assert prompt == self.prompt, 'wrong prompt or duplicate user message'
        tools = body.get('tools') or []
        if self.tool:
            assert sorted(t['name'] for t in tools) == ['manage_workspace', 'read_file']
            [tool] = [t for t in tools if t['name'] == 'read_file']
            assert tool.get('name') == 'read_file' and tool.get('type') == 'function'
            assert tool['parameters']['properties']['path']['type'] == 'string'
        else:
            assert not tools, 'plain inference was offered tools'
        raw = json.dumps(body, ensure_ascii=False)
        assert not any(value in raw for value in (self.token, self.direct_key, self.outside))
        if index == 0:
            assert self.witness not in raw, 'note value leaked before the read'
            assert not any(row.get('type') in ('function_call', 'function_call_output') for row in body['input'])
        else:
            assert self.tool and index == 1, 'unexpected additional inference'
            assert body['input'][:-2] == self.bodies[0]['input'], 'continuation lost the first request'
            call, output = body['input'][-2:]
            assert call['type'] == 'function_call' and call['call_id'] == self.call_id and call['name'] == 'read_file'
            assert json.loads(call['arguments']) == ARGS
            assert output == {'type': 'function_call_output', 'call_id': self.call_id,
                              'output': '2: ' + self.witness}, 'receipt does not contain the actual file slice'

    def events(self, index):
        if self.tool and index == 0:
            completed, = rcall('read_file', ARGS, self.call_id)
            completed['response']['id'] = 'resp_read_' + self.call_id
            item, = completed['response']['output']
            args = item['arguments']
            mid = len(args) // 2
            return [
                {'type': 'response.output_item.added', 'output_index': 0,
                 'item': {**item, 'status': 'in_progress', 'arguments': ''}},
                *({'type': 'response.function_call_arguments.delta', 'output_index': 0,
                   'item_id': item['id'], 'delta': part} for part in (args[:mid], args[mid:])),
                {'type': 'response.output_item.done', 'output_index': 0, 'item': item}, completed,
            ]
        delta, completed = resp(self.answer)
        mid = len(self.answer) // 2
        return [{**delta, 'delta': self.answer[:mid]}, {**delta, 'delta': self.answer[mid:]}, completed]

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == [fx.bearer], 'wrong scoped bearer'
                    assert fx.direct_key not in str(self.headers), 'sent the local provider key'
                    assert not any(key in self.headers for key in ('Proxy-Authorization', 'X-Api-Key', 'Cookie'))
                    if request == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                        return
                    assert request == ('POST', fx.operation), 'unexpected request or wrong alias mount'
                    assert self.headers.get_content_type() == 'application/json'
                    assert 'text/event-stream' in self.headers.get('Accept', '')
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    assert isinstance(body, dict), 'Responses request must be an object'
                    index = len(fx.bodies)
                    fx.validate_body(body, index)
                    fx.bodies.append(body)
                    chunks = [f'event: {row["type"]}\r\ndata: {json.dumps(row, ensure_ascii=False)}\r\n\r\n'.encode()
                              for row in fx.events(index)]
                    self.reply(200, 'text/event-stream', [*chunks, b'data: [DONE]\r\n\r\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

        return Peer

    def ask(self):
        selected = ['-p', f'{self.selected}:{self.model}', '--tools', 'read_file'] if self.tool else []
        return subprocess.run([self.binary, 'ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
                               '--approval', 'prompt', *selected, self.prompt], cwd=self.workspace, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=10)


def journey(source, *, tool):
    with egress_sink() as (sink, blocked), ResponsesJourney(source, sink, tool=tool) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            result = fx.ask()
            effects = drain()
        fx.assert_clean()
        assert not blocked, ('attempted unscoped route', blocked)
        count = 2 if tool else 1
        assert result.returncode == 0, (result.stderr, fx.trace)
        assert result.stdout.strip() == fx.answer, 'streamed answer missing or printed more than once'
        assert not any(value in result.stdout + result.stderr for value in (fx.token, fx.direct_key, fx.witness))
        assert fx.trace == [('GET', DISCOVERY), *[('POST', fx.operation)] * count], fx.trace
        assert len(fx.bodies) == count
        if tool:
            assert effects and all(mask == 0x20 for mask in effects), 'expected a real read and no write'
        else:
            assert not effects, 'plain inference should not open or modify the note'
        assert fx.note.read_text(encoding='utf-8') == fx.original
        fx.only_cli()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    journey(source, tool=False)
    journey(source, tool=True)
    print('PASS: standalone named OpenAI Responses, exact alias, Go tag and authorized stateless read (loopback only)')
