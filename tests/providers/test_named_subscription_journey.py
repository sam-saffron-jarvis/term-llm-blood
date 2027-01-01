#!/usr/bin/env python3
"""Run named Grok and Copilot routes with no SDK sibling and only loopback peers."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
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
CHAT = '/chat/completions'
RESPONSES = '/responses'
ARGS = {'path': 'scope-observation.txt', 'start_line': 2, 'end_line': 2}


@dataclass(frozen=True)
class Route:
    name: str
    kind: str
    model: str
    operation: str
    limit: int
    effort: str = ''

    @property
    def selector(self):
        return self.model + '-' + self.effort if self.effort else self.model

    @property
    def visible(self):
        return 'catalog-' + self.name

    @property
    def local(self):
        return sorted({self.model, self.selector, self.visible, 'not-proxy-authorized'})

    @property
    def remote(self):
        return sorted({self.model, self.selector, self.visible, 'not-locally-authorized'})

    def model_row(self, ident):
        if self.kind == 'grok':
            return {'model': ident, 'api_backend': 'responses', 'max_completion_tokens': self.limit,
                    'reasoning_efforts': [{'value': self.effort}]}
        return {'id': ident, 'vendor': 'OpenAI', 'model_picker_enabled': True,
                'supported_endpoints': [self.operation],
                'capabilities': {'type': 'chat', 'limits': {'max_output_tokens': self.limit},
                                 'supports': {'reasoning_effort': [self.effort] if self.effort else []}}}


GROK = Route('sky-audit', 'grok', 'grok-4.6', RESPONSES, 1123, 'high')
# Same provider type and model, but different scope-specific catalog metadata.
COPILOT_CHAT = Route('work-chat', 'copilot', 'gpt-5.4', CHAT, 1234)
COPILOT_RESP = Route('work-notes', 'copilot', 'gpt-5.4', RESPONSES, 1345, 'high')
ROUTES = (GROK, COPILOT_CHAT, COPILOT_RESP)
BUILTINS = {'grok': 'grok-4.5', 'copilot': 'gpt-4.1'}


class Journey(Fixture):
    def __init__(self, source, sink, tagged):
        super().__init__()
        self.source, self.sink = source, sink
        self.tag = 'lab.north_' + uuid4().hex if tagged else ''
        self.mounts = {name: '/binding/' + uuid4().hex for name in
                       (*BUILTINS, *(route.name for route in ROUTES))}
        self.trace = []

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + uuid4().hex + uuid4().hex
        self.bearer = 'Bearer ' + self.token + ('.' + self.tag if self.tag else '')
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.only_cli()
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        profiles = [(name, name, model, [model]) for name, model in BUILTINS.items()]
        profiles += [(route.name, route.kind, route.model, route.local) for route in ROUTES]
        declarations = ''.join(f'  {name}:\n    type: {kind}\n    model: {model}\n'
                               f'    allowed_models: {json.dumps(allowed)}\n'
                               for name, kind, model, allowed in profiles)
        tag = f'  tag: {self.tag}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {COPILOT_CHAT.name}
provider_discovery: config
providers:
{declarations}proxy:
  url: {self.provider_url}
  token: {self.token}
{tag}  providers: {json.dumps([route.name for route in ROUTES])}
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / ARGS['path']

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    def discovery(self):
        def provider(name, kind, allowed):
            return {'id': name, 'family': 'inference', 'config': {'type': kind, 'allowed_models': allowed},
                    'routes': [{'name': name, 'profile': kind, 'local_prefix': self.mounts[name] + '/',
                                'websocket': False}]}
        # Advertise canonical competitors first; none is selected in proxy.providers.
        return {'revision': 1, 'providers': [
            *(provider(name, name, [model]) for name, model in BUILTINS.items()),
            *(provider(route.name, route.kind, route.remote) for route in ROUTES),
        ]}

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                request = (self.command, self.path)
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == [fx.bearer], 'wrong scoped bearer'
                    assert not any(h in self.headers for h in ('Cookie', 'Proxy-Authorization', 'X-Api-Key'))
                    if request == ('GET', DISCOVERY):
                        return self.doc(200, fx.discovery())
                    route = fx.active
                    mount = fx.mounts[route.name]
                    if request == ('GET', mount + '/models'):
                        ids = [route.model, route.visible, 'not-proxy-authorized', 'not-locally-authorized']
                        return self.doc(200, {'data': [route.model_row(ident) for ident in ids]})
                    assert request == ('POST', mount + route.operation), 'wrong exact binding or codec'
                    assert self.headers.get_content_type() == 'application/json'
                    assert 'text/event-stream' in self.headers.get('Accept', '')
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    fx.verify_body(json.loads(self.rfile.read(size)), self.headers)
                    self.reply(200, 'text/event-stream', fx.events())
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = route

        return Peer

    def verify_body(self, body, headers):
        route = self.active
        index = len(self.bodies)
        assert index < 2, 'extra inference POST'
        assert body['model'] == route.model and body['stream'] is True
        serialized = json.dumps(body, ensure_ascii=False)
        assert self.token not in serialized and self.outside not in serialized
        assert (self.witness in serialized) == bool(index), 'data arrived outside its authorized follow-up'
        if route.operation == RESPONSES:
            key = 'input'
            assert {'messages', 'previous_response_id'}.isdisjoint(body) and body.get('store') is not True
            assert body['max_output_tokens'] == route.limit, 'catalog cap came from the wrong scope'
            assert body['reasoning']['effort'] == route.effort
            assert body['prompt_cache_key']
            if index:
                assert self.bodies[0]['prompt_cache_key'] == body['prompt_cache_key']
            tools = body['tools']
            if index:
                tool, output = body[key][-2:]
                assert tool['type'] == 'function_call' and tool['call_id'] == self.call_id
                assert tool['name'] == 'read_file' and json.loads(tool['arguments']) == ARGS
                assert output['type'] == 'function_call_output' and output['call_id'] == self.call_id
                observed = output['output']
        else:
            key = 'messages'
            assert 'input' not in body and body['max_tokens'] == route.limit
            tools = [row['function'] for row in body['tools'] if row['type'] == 'function']
            if index:
                observed = receipt(body[key], self.call_id, 'read_file', ARGS)
        if route.kind == 'grok':
            assert headers.get_all('X-Grok-Model-Override') == [route.model]
            assert headers.get_all('X-Grok-Session-Id') == [body['prompt_cache_key']]
        else:
            assert 'X-Grok-Model-Override' not in headers
        assert sorted(spec['name'] for spec in tools) == ['manage_workspace', 'read_file'], 'unexpected tool exposed'
        user = [text_content(row) for row in body[key] if row.get('role') == 'user']
        assert user == [self.prompt], 'wrong user message'
        if index:
            assert body[key][:-2] == self.bodies[0][key], 'original turn changed in the follow-up'
            assert observed.rstrip('\n') == '2: ' + self.witness, 'wrong tool receipt contents'
        self.bodies.append(body)

    def events(self):
        responses = self.active.operation == RESPONSES
        if responses and len(self.bodies) == 1:
            done, = rcall('read_file', ARGS, self.call_id)
            done['response']['id'] = 'resp_' + self.call_id
            item, = done['response']['output']
            rows = [{'type': 'response.output_item.done', 'output_index': 0, 'item': item}, done]
        elif responses:
            delta, done = resp(''.join(self.parts))
            done['response']['output'] = []  # The final text must come from the actual stream.
            rows = [{**delta, 'delta': part} for part in self.parts] + [done]
        elif len(self.bodies) == 1:
            rows = call('read_file', ARGS, self.call_id)
        else:
            opening, done = answer(self.parts[0])
            middle, _ = answer(self.parts[1])
            rows = [opening, middle, done]
        chunks = [((f'event: {row["type"]}\n' if responses else '') +
                  'data: ' + json.dumps(row) + '\n\n').encode() for row in rows]
        return chunks + [b'data: [DONE]\n\n']

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=6)
        assert self.token not in result.stdout + result.stderr, 'synthetic caller token leaked'
        self.assert_clean()
        self.only_cli()
        return result

    def check_inference(self, route):
        self.active, self.bodies = route, []
        self.call_id = 'call_' + uuid4().hex
        self.prompt = f'Read only line 2 in {ARGS["path"]}. Prompt {uuid4().hex}.'
        self.witness = 'requested value café ' + uuid4().hex
        self.outside = 'unrequested value ' + uuid4().hex
        original = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(original, encoding='utf-8')
        self.parts = ('Authorized aliased stream: ', uuid4().hex)
        # Exercise default startup selection as well as explicit name:model.
        selection = [] if route == COPILOT_CHAT else ['-p', route.name + ':' + route.selector]
        start = len(self.trace)
        with watch_effect(self.note, opens=True) as drain:
            result = self.run('ask', '--porcelain', '--no-search', '--no-session', '--skills', 'none',
                              '--approval', 'prompt', '--tools', 'read_file', '--max-output-tokens', '4096', *selection, self.prompt)
            hits = drain()
        mount = self.mounts[route.name]
        expected = [('GET', DISCOVERY), ('GET', mount + '/models'), ('POST', mount + route.operation),
                    ('POST', mount + route.operation)]
        assert self.trace[start:] == expected, (route.name, self.trace[start:], result.stderr)
        assert len(self.bodies) == 2
        assert result.returncode == 0 and result.stdout.strip() == ''.join(self.parts), result.stderr
        assert hits and all(mask == 0x20 for mask in hits), 'file was not actually opened read-only'
        assert self.note.read_text(encoding='utf-8') == original

    def check_listing(self, route):
        self.active = route
        start = len(self.trace)
        result = self.run('models', '--refresh', '--json', '-p', route.name)
        assert self.trace[start:] == [('GET', DISCOVERY), ('GET', self.mounts[route.name] + '/models')], (
            route.name, self.trace[start:], result.stderr)
        assert result.returncode == 0, result.stderr
        ids = {row['id'] for row in json.loads(result.stdout)}
        assert ids == {route.model, route.visible}, ('catalog escaped an exact alias allowlist', ids)


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    for tagged in (False, True):
        with egress_sink() as (sink, blocked), Journey(Path(sys.argv[1]), sink, tagged) as fx:
            for route in ROUTES:
                fx.check_inference(route)
            for route in ROUTES:
                fx.check_listing(route)
            assert not blocked, ('unexpected egress or public catalog access', blocked)
    print('PASS: concurrent configured aliases, scoped catalogs and real read_file follow-ups (loopback only)')
