#!/usr/bin/env python3
"""Offline policy and terminal-failure boundaries for typed inference aliases."""

from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture, receipt
from opencode_fixture import answer, call, resp, rcall
from test_grok_journey import egress_sink
from test_tagged_controls import document, stream

DISCOVERY = ('GET', '/_proxy/client/v2/providers')
TAG = 'Control_1.west-2'
PROMPT = 'Run the requested scope check and report its result.'
REPLY = 'The selected fixture route replied.'
DIRECT = 'synthetic-unused-direct-key'
PRIVATE = 'synthetic-private-peer-message'


@dataclass(frozen=True)
class Route:
    name: str
    kind: str
    model: str
    endpoint: str

    @property
    def responses(self):
        return self.endpoint == 'responses'

    def catalog(self):
        row = {'id': self.model, 'api_backend': self.endpoint}
        if self.kind == 'grok':
            row['reasoning_efforts'] = [{'value': 'high'}]
        else:
            row.update(model_picker_enabled=True, vendor='OpenAI',
                       capabilities={'type': 'chat', 'supports': {'reasoning_effort': ['high']}},
                       supported_endpoints=['/' + self.endpoint])
        return document({'data': [row]})


GROK = Route('north-grok', 'grok', 'grok-4.6', 'responses')
CHAT = Route('west-copilot', 'copilot', 'gpt-4.1', 'chat/completions')
RESPONSES = Route('east-copilot', 'copilot', 'gpt-5.4', 'responses')


class Controls(Fixture):
    def isolate(self, source, sink):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(source, self.cli)
        assert not self.cli.is_symlink() and not self.cli.samefile(source)
        self.env.pop('TERM_LLM_CONFIG')  # Use ordinary XDG config lookup.
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=sink + '/blocked-public-catalog')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = sink
        self.config.chmod(0o600)
        self.token = 'sk-tlp-' + token_hex(32)

    def _handler(self):
        fixture = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def respond(self):
                size = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b''
                op = self.command, self.path
                trusted = (self.headers.get_all('Authorization') == ['Bearer ' + fixture.bearer]
                           and not any(name in self.headers for name in (
                               'Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Fixture-Direct')))
                fixture.trace.append((op, trusted, raw, self.headers.get('X-Grok-Model-Override')))
                replies = fixture.replies.get(op)
                if not trusted:
                    reply = document({}, 401)
                elif replies:
                    reply = replies.popleft()
                else:
                    reply = fixture.endpoints.get(op, document({}, 403))
                status, mime, data, headers = reply
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(data)))
                for key, value in headers:
                    self.send_header(key, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(data)
                    except ConnectionError:
                        pass

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = respond

        return Peer

    def ask(self, route, label, *, tag=TAG, effort=False, local=None, remote=None, role=None,
            routes='single', expected='success', error=None, tools='none', replies=()):
        selector = route.model + ('-high' if effort else '')
        ids = list(dict.fromkeys((route.model, selector)))
        lookup = route.kind == 'copilot' or effort
        self.bearer = self.token + ('.' + tag if tag else '')
        self.trace, self.endpoints = [], {}
        names = (route.kind, 'neighbor-' + route.kind, route.name)
        answer_stream = stream((resp if route.responses else answer)(REPLY))
        mounts = {}
        providers = []
        blocks = []
        for name in names:
            mount = '/scoped/' + token_hex(8) + '/'
            mounts[name] = mount
            config = {'type': route.kind, 'allowed_models': ids if remote is None or name != route.name else remote}
            advertised = [{'name': name + '-mount', 'profile': route.kind, 'local_prefix': mount,
                           'websocket': False}]
            if name == route.name and routes in {'ambiguous', 'mixed'}:
                advertised.append({**advertised[0], 'name': name + '-alternate',
                                   'local_prefix': '/alternative/' + token_hex(8) + '/'})
                if routes == 'mixed':
                    advertised[1]['profile'] = 'copilot' if route.kind == 'grok' else 'grok'
            elif name == route.name and routes == 'different-type':
                advertised[0]['profile'] = 'copilot' if route.kind == 'grok' else 'grok'
                config.pop('type')
            if name != route.name or routes != 'missing':
                providers.append({'id': name, 'family': 'inference', 'routes': advertised, 'config': config})
            for entry in advertised:
                prefix = entry['local_prefix']
                self.endpoints['GET', prefix + 'models'] = route.catalog()
                self.endpoints['POST', prefix + route.endpoint] = answer_stream
            blocks.append(f'''  {name}:
    type: {route.kind}
    model: {route.model}
    base_url: "{self.provider_url}/direct-{name}"
    api_key: "{DIRECT}"
    headers:
      X-Fixture-Direct: never-forward
''')
            if name != route.name or local is not None:
                blocks.append(f'    allowed_models: {json.dumps(ids if name != route.name else local)}\n')
        self.endpoints[DISCOVERY] = document({'revision': 1, 'providers': providers})
        models = ('GET', mounts[route.name] + 'models')
        post = ('POST', mounts[route.name] + route.endpoint)
        # Replay would succeed, so a second attempt cannot conceal a terminal failure.
        self.replies = {post: deque(replies)}
        yaml = f'default_provider: {route.name}\nprovider_discovery: config\nproviders:\n' + ''.join(blocks)
        yaml += (f'proxy:\n  url: "{self.provider_url}"\n  token: "{self.token}"\n'
                 f'  providers: {json.dumps(names)}\n')
        if tag is not None:
            yaml += f'  tag: {json.dumps(tag)}\n'
        if role is not None:
            yaml += f'agents:\n  preferences:\n    developer:\n      allowed_models: {json.dumps(role)}\n'
        self.config.write_text(yaml, encoding='utf-8')
        result = subprocess.run(
            [self.cli, 'ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
             '--approval', 'prompt', '--tools', tools, '-p', f'{route.name}:{selector}',
             *(['@developer'] if role is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=3,
        )
        output = result.stdout + result.stderr
        assert not any(value in output for value in (self.token, DIRECT, PRIVATE)), (label, 'private data escaped')
        assert list(self.cli.parent.iterdir()) == [self.cli]
        trace = [entry[0] for entry in self.trace]
        discovery = [DISCOVERY]
        catalog = discovery + ([models] if lookup else [])
        traces = {'preflight': ([], discovery), 'discovery': (discovery,), 'catalog': (catalog,),
                  'single-post': (catalog + [post],), 'continuation': (catalog + [post, post],),
                  'success': (catalog + [post],)}
        assert trace in traces[expected], (label, trace, traces[expected], output)
        if trace:
            assert 'provider sdk adapter' not in output.lower(), (label, output)
        assert not self.replies[post], (label, 'the expected request never consumed its scripted reply')
        if expected in {'success', 'continuation'}:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, output)
        else:
            assert result.returncode != 0 and REPLY not in output and result.stderr.strip(), (label, output)
            if error is not None:
                assert error.lower() in output.lower(), (label, output)
        posts = []
        for op, trusted, raw, override in self.trace:
            assert trusted and all(value.encode() not in raw for value in (self.token, DIRECT)), (
                label, op, 'the request carried the wrong identity')
            if op[0] == 'GET':
                assert not raw
                continue
            body = json.loads(raw)
            assert body['model'] == route.model and body['stream'] is True, (label, body)
            if route.responses:
                assert 'input' in body and 'messages' not in body, (label, body)
                if route.kind == 'grok':
                    assert override == route.model and body['store'] is False, (label, body)
                if effort:
                    assert body['reasoning'] == {'effort': 'high', 'summary': 'auto'}, (label, body)
            else:
                assert 'messages' in body and 'input' not in body and override is None, (label, body)
                if effort:
                    assert body['reasoning_effort'] == 'high', (label, body)
            posts.append(body)
        return posts


def admission(fx):
    for route in (GROK, CHAT):
        fx.ask(route, 'an explicit alias type must match its selected route', routes='different-type', expected='discovery')
        fx.ask(route, 'a missing alias cannot use the built-in or same-type alias', routes='missing', expected='discovery')
        fx.ask(route, 'multiple advertised mounts cannot pick the first', routes='ambiguous', expected='discovery')
        fx.ask(route, 'a second inference type on the same alias is still ambiguous',
               routes='mixed', expected='discovery')
        fx.ask(route, 'a unique exact mount succeeds with the same decoys present')
        fx.ask(route, 'the built-in local model allowlist cannot authorize this alias', local=['other-model'],
               expected='preflight', error='allowed_models')
        fx.ask(route, 'the canonical role grant does not authorize the alias', role=[route.kind + ':*'],
               expected='preflight', error='allowed_models')
        fx.ask(route, 'the same role bound to the exact alias succeeds', role=[route.name + ':' + route.model])
        fx.ask(route, 'authorized selector cannot bypass resolved wire model ceiling', effort=True,
               remote=[route.model + '-high'], expected='catalog', error='allowed_models')
        fx.ask(route, 'the neighboring local grants cannot admit the resolved ID', effort=True,
               local=[route.model + '-high'], expected='catalog', error='allowed_models')
        selector = route.name + ':' + route.model + '-high'
        fx.ask(route, 'a canonical role grant cannot authorize the resolved alias ID', effort=True,
               role=[selector, route.kind + ':' + route.model], expected='catalog', error='allowed_models')
        fx.ask(route, 'exact alias role grants authorize selector and resolved ID', effort=True,
               role=[selector, route.name + ':' + route.model])
        fx.ask(route, 'allowing the wire model as well succeeds on the exact route', effort=True,
               remote=[route.model + '-high', route.model])


def terminal_failure(fx):
    payload = {'error': {'message': PRIVATE + ' ' + fx.token}}
    fx.ask(CHAT, 'tagged throttling cannot retry, change mounts, or fall back to direct',
           replies=[document(payload, 429, (('Retry-After', '0'),))], expected='single-post')
    fx.ask(RESPONSES, 'untagged redirect cannot change transports or scope', tag=None,
           replies=[document(payload, 307, (('Location', fx.provider_url + '/alternative/responses'),))],
           expected='single-post')
    fx.ask(RESPONSES, 'an untagged successful response uses the same Responses route shape', tag=None)


def approval(fx):
    target = fx.workspace / 'keep.txt'
    original = b'Keep this disposable file unchanged.\n'
    target.write_bytes(original)
    args = {'path': target.name, 'content': 'This proposal was not approved.\n'}
    for route in (GROK, CHAT):
        ident = 'call_' + token_hex(8)
        proposal = stream((rcall if route.responses else call)('write_file', args, ident))
        first, follow = fx.ask(route, 'a denied write stays denied on the scoped tool continuation',
                               tools='write_file', replies=[proposal], expected='continuation')
        offered = first['tools']
        if route.responses:
            assert sorted(tool['name'] for tool in offered) == ['manage_workspace', 'write_file']
            invocation, = [item for item in follow['input'] if item.get('type') == 'function_call']
            assert invocation['call_id'] == ident and invocation['name'] == 'write_file'
            assert json.loads(invocation['arguments']) == args
            output, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
            assert output['call_id'] == ident
            denial = output['output']
        else:
            assert sorted(tool['function']['name'] for tool in offered) == ['manage_workspace', 'write_file']
            denial = receipt(follow['messages'], ident, 'write_file', args)
        assert 'interactive approval required' in denial.lower() and target.read_bytes() == original


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    if not source.is_absolute() or not source.is_file() or not os.access(source, os.X_OK):
        raise SystemExit('supply an absolute path to an executable')
    with egress_sink() as (sink, attempts), Controls() as fixture:
        fixture.isolate(source.resolve(), sink)
        admission(fixture)
        terminal_failure(fixture)
        approval(fixture)
        assert not attempts, ('unexpected egress attempt', attempts)
    print('PASS: typed aliases retain exact mount and model policy, terminal failures, and tool approvals')
