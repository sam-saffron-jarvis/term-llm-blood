#!/usr/bin/env python3
"""Run scoped Bedrock Responses and its local tool loop from a CLI-only copy."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from opencode_fixture import rcall
from test_grok_journey import FixtureHandler, answer_events, egress_sink, reasoning

DISCOVERY = '/_proxy/client/v2/providers'
WIRE_MODEL = 'global.openai.gpt-6-luna'
OTHER_MODEL = 'openai.gpt-6-other'
ALIAS = 'lab-model-high'
SYSTEM = 'Use only the synthetic fixture data in the current turn.'


class BedrockJourney(Fixture):
    def __init__(self, source, sink, *, read):
        super().__init__()
        self.source = source
        self.sink = sink
        self.read = read
        self.name = 'bedrock' if read else 'research-runtime'
        self.selector = WIRE_MODEL + '-high' if read else ALIAS
        self.allowed = [self.selector, WIRE_MODEL] + ([] if read else [OTHER_MODEL])
        self.mount = '/private/' + uuid4().hex + '/bedrock/'
        self.endpoint = self.mount + 'openai/v1/responses'
        self.call_id = 'call_read_' + uuid4().hex
        self.outside = 'Outside slice ' + uuid4().hex
        self.witness = 'Local observation 雪 ' + uuid4().hex
        self.prompt = 'Synthetic request ' + uuid4().hex
        self.answer = ('Scoped ', 'Responses café ', uuid4().hex)
        self.trace = []
        self.bodies = []

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + uuid4().hex + uuid4().hex
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.assert_no_helper()
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        AWS_EC2_METADATA_DISABLED='true', OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        mapping = '' if self.read else f'    model_map: {{{ALIAS}: {WIRE_MODEL}, lab-model: {OTHER_MODEL}}}\n'
        self.config.write_text(f'''default_provider: {self.name}
provider_discovery: config
providers:
  {self.name}:
    type: bedrock
    model: {self.selector}
    base_url: {self.provider_url}/inactive/
    headers: {{X-Fixture-Local: inactive}}
    allowed_models: {json.dumps(self.allowed)}
{mapping}proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [{self.name}]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / 'sample.txt'
        self.args = {'path': str(self.note), 'start_line': 2, 'end_line': 2}
        self.note_content = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.note_content, encoding='utf-8')

    def assert_no_helper(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'expected a physical CLI-only directory'

    def discovery(self):
        def advertised(name, mount):
            return {'id': name, 'family': 'inference', 'config': {'type': 'bedrock', 'allowed_models': self.allowed},
                    'routes': [{'name': name, 'profile': 'bedrock', 'local_prefix': mount, 'websocket': False}]}

        providers = [advertised(self.name, self.mount)]
        if self.name != 'bedrock':
            providers.insert(0, advertised('bedrock', '/unselected/bedrock/'))
        return {'revision': 1, 'providers': providers}

    def check_body(self, body):
        index = len(self.bodies)
        assert index == 0 or self.read and index == 1, 'unexpected extra inference request'
        assert body['model'] == WIRE_MODEL and body['stream'] is True and body['store'] is False
        assert 'reasoning.encrypted_content' in body['include']
        assert body['reasoning'] == ({'effort': 'high', 'summary': 'auto'} if self.read else {'summary': 'auto'})
        assert {'messages', 'anthropic_version', 'previous_response_id'}.isdisjoint(body)
        assert 0 < len(body['prompt_cache_key']) <= 64
        data = body['input']
        assert any(row.get('role') == 'developer' and SYSTEM in json.dumps(row) for row in data), (
            'Bedrock system instructions must be sent as developer input')
        assert any(row.get('role') == 'user' and self.prompt in json.dumps(row) for row in data)
        raw = json.dumps(body, ensure_ascii=False)
        assert self.token not in raw and self.outside not in raw
        assert (self.witness in raw) == bool(index), 'file bytes appeared outside the follow-up'
        tools = body.get('tools') or []
        if self.read:
            tool, = [row for row in tools if row.get('name') == 'read_file']
            assert tool['type'] == 'function' and tool['name'] == 'read_file'
            assert tool['parameters']['properties']['path']['type'] == 'string'
        else:
            assert not tools
        if index:
            assert body['prompt_cache_key'] == self.bodies[0]['prompt_cache_key']
            prior, call_item, output = data[-3:]
            assert data[:-3] == self.bodies[0]['input'], 'the follow-up lost the original input'
            assert prior == reasoning(self.call_id), 'encrypted reasoning was not replayed'
            assert call_item['type'] == 'function_call' and call_item['call_id'] == self.call_id
            assert call_item['name'] == 'read_file' and json.loads(call_item['arguments']) == self.args
            assert output == {'type': 'function_call_output', 'call_id': self.call_id,
                              'output': '2: ' + self.witness}, 'expected the actual authorized slice'

    def read_events(self):
        terminal, = rcall('read_file', self.args, self.call_id)
        item, = terminal['response']['output']
        prior = reasoning(self.call_id)
        terminal['response']['id'] = 'resp_' + self.call_id
        terminal['response']['output'].insert(0, prior)
        args = item['arguments']
        split = args.index('sample.txt') + 2
        return [
            {'type': 'response.output_item.done', 'output_index': 0, 'item': prior},
            {'type': 'response.output_item.added', 'output_index': 1,
             'item': {**item, 'status': 'in_progress', 'arguments': ''}},
            *({'type': 'response.function_call_arguments.delta', 'output_index': 1,
               'item_id': item['id'], 'delta': delta} for delta in (args[:split], args[split:])),
            {'type': 'response.output_item.done', 'output_index': 1, 'item': item},
            terminal,
        ]

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                request = (self.command, self.path)
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'wrong scoped bearer'
                    assert not any(h.lower().startswith('x-amz-') or h.lower() in ('cookie', 'x-api-key', 'proxy-authorization')
                                   for h in self.headers), 'unexpected authentication header'
                    assert not any(key in self.headers for key in ('X-Fixture-Local', 'Session_id', 'Copilot-Integration-Id'))
                    if request == ('GET', DISCOVERY):
                        # A command is bound to its initial configuration. A
                        # later file replacement must not re-route a tool turn.
                        config = fx.config.read_text(encoding='utf-8')
                        fx.config.write_text(config.replace(fx.token, 'synthetic-new-caller-token')
                                             .replace(WIRE_MODEL, OTHER_MODEL), encoding='utf-8')
                        return self.doc(200, fx.discovery())
                    assert request == ('POST', fx.endpoint), 'not the exact scoped Bedrock Responses route'
                    assert self.headers.get_content_type() == 'application/json'
                    assert 'text/event-stream' in self.headers.get('Accept', '')
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    fx.check_body(body)
                    turn = fx.read_events() if fx.read and not fx.bodies else answer_events(fx.answer)
                    fx.bodies.append(body)
                    chunks = [f'event: {row["type"]}\r\ndata: {json.dumps(row, ensure_ascii=False)}\r\n\r\n'.encode()
                              for row in turn]
                    self.reply(200, 'text/event-stream', [*chunks, b'data: [DONE]\r\n\r\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = route

        return Peer

    def ask(self):
        argv = [str(self.binary), 'ask', '--text', '--no-session', '--no-search', '--approval', 'prompt',
                '--system-message', SYSTEM, '--tools', 'read_file' if self.read else 'none']
        if self.read:
            argv += ['-p', f'{self.name}:{self.selector}']
        return subprocess.run([*argv, self.prompt], cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, encoding='utf-8', timeout=15)


def journey(binary, *, read):
    with egress_sink() as (sink, blocked), BedrockJourney(binary, sink, read=read) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            proc = fx.ask()
            hits = drain()
        fx.assert_clean()
        assert not blocked, ('unexpected egress or catalog call', blocked)
        count = 2 if read else 1
        assert fx.trace == [('GET', DISCOVERY), *[('POST', fx.endpoint)] * count], (
            fx.trace, proc.returncode, proc.stderr)
        assert len(fx.bodies) == count
        assert proc.returncode == 0 and proc.stdout.strip().splitlines()[-1:] == [''.join(fx.answer)], (proc.stdout, proc.stderr)
        assert not any(value in proc.stdout + proc.stderr for value in (fx.token, fx.witness, fx.outside))
        assert (bool(hits) == read) and all(mask == 0x20 for mask in hits), 'expected only the authorized file open'
        assert fx.note.read_text(encoding='utf-8') == fx.note_content
        fx.assert_no_helper()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    journey(binary, read=True)
    journey(binary, read=False)
    print('PASS: standalone Bedrock Responses with scoped model/effort, a real read, and exact alias precedence (loopback only)')
