#!/usr/bin/env python3
"""Standalone tagged Grok/Copilot tool journeys against numeric loopback only."""

from dataclasses import dataclass
import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content
from opencode_fixture import answer, call, rcall, resp
from test_grok_journey import FixtureHandler, egress_sink


DISCOVERY = '/_proxy/client/v2/providers'
ARGS = {'path': 'observation-tagged.txt', 'start_line': 2, 'end_line': 2}
CAP = 1234


@dataclass(frozen=True)
class Route:
    provider: str
    base_model: str
    endpoint: str
    effort: str = ''

    @property
    def selector(self):
        return self.base_model + '-' + self.effort if self.effort else self.base_model

    @property
    def allowed(self):
        return list(dict.fromkeys((self.base_model, self.selector)))


ROUTES = (
    Route('grok', 'grok-4.6', 'responses', 'high'),
    Route('copilot', 'gpt-4.1', 'chat/completions'),
    Route('copilot', 'gpt-5.4', 'responses'),
)


class Journey(Fixture):
    def __init__(self, source, route, sink):
        super().__init__()
        self.source, self.route, self.sink = source, route, sink
        self.mount = f'/fixture/{uuid4().hex}/{route.provider}/'
        self.tag = 'Lab.north_' + uuid4().hex
        self.call_id = 'call_' + uuid4().hex
        self.prompt = f'Read only line 2 in {ARGS["path"]}. Prompt {uuid4().hex}.'
        self.witness = 'requested line 雪 ' + uuid4().hex
        self.outside = 'unrequested line ' + uuid4().hex
        self.parts = ('Tagged stream ', 'returned a café reply ', uuid4().hex)
        self.trace, self.bodies = [], []

    def _setup(self, root):
        super()._setup(root)  # inherited private short /tmp home, workspace and listener
        self.token = 'sk-tlp-' + token_hex(32)
        self.note = self.workspace / ARGS['path']
        self.original = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.original, encoding='utf-8')
        isolated = root / 'bin'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.only_cli()
        self.env.update(PATH=str(isolated), NO_COLOR='1', NO_PROXY='127.0.0.1',
                        no_proxy='127.0.0.1', OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        route = self.route
        self.config.write_text(f'''default_provider: {route.provider}
provider_discovery: config
providers:
  {route.provider}:
    type: {route.provider}
    model: {route.base_model}
    models: {json.dumps(route.allowed)}
    allowed_models: {json.dumps(route.allowed)}
proxy:
  url: {self.provider_url}
  token: {self.token}
  tag: {self.tag}
  providers: [{route.provider}]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    def discovery(self):
        provider = self.route.provider
        return {'revision': 1, 'providers': [{
            'id': provider, 'family': 'inference',
            'config': {'allowed_models': self.route.allowed},
            'routes': [{'name': provider, 'profile': provider,
                        'local_prefix': self.mount, 'websocket': False}],
        }]}

    def catalog(self):
        route = self.route
        model = {'id': route.base_model}
        if route.provider == 'grok':
            model.update(api_backend='responses', max_completion_tokens=CAP,
                         reasoning_efforts=[{'value': route.effort}])
        else:
            model.update(vendor='OpenAI', model_picker_enabled=True, policy={'state': 'enabled'},
                         capabilities={'type': 'chat', 'limits': {'max_output_tokens': CAP,
                                                                  'max_prompt_tokens': 65536}},
                         supported_endpoints=['/' + route.endpoint])
        return {'data': [model]}

    def check_post(self, body):
        route = self.route
        index = len(self.bodies)
        assert index in (0, 1), 'unexpected extra inference POST'
        assert body['model'] == route.base_model and body['stream'] is True
        wire = json.dumps(body, ensure_ascii=False)
        assert all(x not in wire for x in (self.token, self.tag, self.outside)), 'non-input bytes reached inference'
        if not index:
            assert self.witness not in wire, 'workspace bytes sent before the authorized read'
        if route.endpoint == 'responses':
            assert {'messages', 'previous_response_id'}.isdisjoint(body) and body.get('store') is not True
            assert body['max_output_tokens'] == CAP, 'the scoped catalog cap was not applied'
            if route.effort:
                assert body['reasoning'] == {'effort': route.effort, 'summary': 'auto'}
            channel = 'input'
            tools = body['tools']
            if index:
                tool_call, output = body[channel][-2:]
                assert tool_call['type'] == 'function_call' and tool_call['call_id'] == self.call_id
                assert tool_call['name'] == 'read_file' and json.loads(tool_call['arguments']) == ARGS
                assert output['type'] == 'function_call_output' and output['call_id'] == self.call_id
                result = output['output']
        else:
            assert 'input' not in body and body['max_tokens'] == CAP, 'the scoped catalog cap was not applied'
            channel = 'messages'
            tools = [spec['function'] for spec in body['tools'] if spec['type'] == 'function']
            if index:
                result = receipt(body[channel], self.call_id, 'read_file', ARGS)
        assert sorted(tool['name'] for tool in tools) == ['manage_workspace', 'read_file']
        assert [text_content(row) for row in body[channel] if row.get('role') == 'user'] == [self.prompt]
        if index:
            assert body[channel][:-2] == self.bodies[0][channel], 'continuation did not retain original request'
            assert result.rstrip('\n') == '2: ' + self.witness, 'wrong file slice in paired tool receipt'
        self.bodies.append(body)

    def events(self):
        responses = self.route.endpoint == 'responses'
        if responses:
            if len(self.bodies) == 1:
                done, = rcall('read_file', ARGS, self.call_id)
                done['response']['id'] = 'resp_' + self.call_id
                item, = done['response']['output']
                rows = [{'type': 'response.output_item.done', 'output_index': 0, 'item': item}, done]
            else:
                delta, done = resp(''.join(self.parts))
                done['response']['output'] = []  # answer must come from the stream deltas
                rows = [{**delta, 'delta': part} for part in self.parts] + [done]
        elif len(self.bodies) == 1:
            rows = call('read_file', ARGS, self.call_id)
        else:
            delta, done = answer(self.parts[0])
            rows = [delta] + [{**delta, 'choices': [dict(index=0, delta={'content': part}, finish_reason=None)]}
                              for part in self.parts[1:]] + [done]
        chunks = []
        for row in rows:
            event = f'event: {row["type"]}\r\n' if responses else ''
            chunks.append((event + 'data: ' + json.dumps(row, ensure_ascii=False) + '\r\n\r\n').encode())
        return chunks + [b'data: [DONE]\r\n\r\n']

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                step = (self.command, self.path)
                fx.trace.append(step)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token + '.' + fx.tag], (
                        'expected exactly one caller bearer with the configured tag')
                    assert not any(h in self.headers for h in
                                   ('Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Userid'))
                    if step == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                    elif step == ('GET', fx.mount + 'models'):
                        self.doc(200, fx.catalog())
                    else:
                        assert step == ('POST', fx.mount + fx.route.endpoint), 'not the advertised provider operation'
                        assert 'text/event-stream' in self.headers.get('Accept', '')
                        assert self.headers.get_content_type() == 'application/json'
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 1024 * 1024
                        fx.check_post(json.loads(self.rfile.read(size)))
                        self.reply(200, 'text/event-stream', fx.events())
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Peer

    def ask(self):
        return subprocess.run([
            str(self.binary), 'ask', '--porcelain', '--no-search', '--no-session', '--approval', 'prompt',
            '--tools', 'read_file', '--max-output-tokens', '4096',
            '-p', f'{self.route.provider}:{self.route.selector}', self.prompt,
        ], cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding='utf-8', timeout=18)

    def check_listing(self):
        # The same credential also authenticates the separate catalog command.
        # Run after inference so that listing cannot prime the stream selection.
        start = len(self.trace)
        result = subprocess.run([self.binary, 'models', '--refresh', '--json', '-p', self.route.provider],
                                cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding='utf-8', timeout=6)
        assert self.trace[start:] == [('GET', DISCOVERY), ('GET', self.mount + 'models')]
        assert not any(value in result.stdout + result.stderr for value in (self.token, self.tag))
        assert result.returncode == 0, result.stderr
        ids = [row['id'] for row in json.loads(result.stdout)]
        assert self.route.base_model in ids and set(ids) <= set(self.route.allowed)
        self.only_cli()

    def check(self):
        with watch_effect(self.note, opens=True) as drain:
            result = self.ask()
            hits = drain()
        self.assert_clean()
        diagnostics = result.stdout + result.stderr
        for private in (self.token, self.tag, self.witness, self.outside):
            assert private not in diagnostics, 'fixture identity or workspace content leaked in CLI output'
        want = [('GET', DISCOVERY), ('GET', self.mount + 'models')]
        want += [('POST', self.mount + self.route.endpoint)] * 2
        assert self.trace == want, (self.route.provider, self.route.endpoint, self.trace, result.stderr)
        assert len(self.bodies) == 2
        assert result.returncode == 0 and result.stdout.strip() == ''.join(self.parts), result
        assert hits and all(mask == 0x20 for mask in hits), 'expected an actual file open and no modification'
        assert self.note.read_text(encoding='utf-8') == self.original
        self.only_cli()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for route in ROUTES:
        with egress_sink() as (sink, blocked), Journey(Path(sys.argv[1]), route, sink) as fx:
            fx.check()
            fx.check_listing()
            assert not blocked, ('unexpected egress or public catalog access', blocked)
    print('PASS: standalone tagged Grok Responses effort and Copilot Chat/Responses with real reads (loopback only)')
