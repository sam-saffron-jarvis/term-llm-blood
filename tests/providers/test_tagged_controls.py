#!/usr/bin/env python3
"""Offline boundaries for proxy.tag on canonical delegated Grok and Copilot."""

from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture, receipt
from opencode_fixture import answer, call, rcall, resp


DISCOVERY = ('GET', '/_proxy/client/v2/providers')
TAG = 'Fixture.0_-' + 'x' * 53  # Maximum 64 characters, including all allowed punctuation.
PROMPT = 'Answer the synthetic proxy attribution test.'
REPLY = 'Scoped stream reached the expected fixture mount.'
DIRECT = 'synthetic-unused-direct-key'
PRIVATE = 'synthetic-private-peer-message'


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    endpoint: str

    @property
    def selector(self):
        return self.model + '-high'

    def row(self):
        return {'id': self.model, 'api_backend': self.endpoint,
                'model_picker_enabled': True, 'vendor': 'OpenAI',
                'capabilities': {'type': 'chat', 'supports': {'reasoning_effort': ['high']}},
                'supported_endpoints': ['/' + self.endpoint]}

    @property
    def responses(self):
        return self.endpoint == 'responses'

    def reply(self, text):
        return (resp if self.responses else answer)(text)


GROK = Route('grok', 'grok-4.6', 'responses')
CHAT = Route('copilot', 'gpt-4.1', 'chat/completions')
RESPONSES = Route('copilot', 'gpt-5.4', 'responses')


def document(value, status=200, headers=()):
    return status, 'application/json', json.dumps(value).encode(), headers


def stream(events, *, complete=True):
    return (200, 'text/event-stream',
            b''.join(f'data: {json.dumps(event)}\n\n'.encode() for event in events)
            + (b'data: [DONE]\n\n' if complete else b''), ())


class Controls(Fixture):
    def isolate(self, binary):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(binary, self.cli)
        assert not self.cli.is_symlink() and not self.cli.samefile(binary)
        self.env.update(PATH=str(bindir), NO_COLOR='1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/blocked-public-catalog')
        self.config.chmod(0o600)
        self.secret = 'sk-tlp-' + secrets.token_hex(32)

    def _handler(self):
        fixture = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def respond(self):
                op = self.command, self.path
                size = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b''
                trusted = (self.headers.get_all('Authorization') == ['Bearer ' + fixture.expected_token]
                           and not any(name in self.headers for name in (
                               'Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Fixture-Direct')))
                fixture.trace.append((op, trusted, raw, self.headers.get('X-Grok-Model-Override')))
                if not trusted:
                    reply = document({}, 401)
                elif op == DISCOVERY:
                    reply = fixture.discovery
                elif op == fixture.models:
                    reply = fixture.catalog
                elif op == fixture.inference:
                    # A replay could succeed, so it cannot mask the original failure.
                    reply = fixture.replies.popleft() if fixture.replies else fixture.success
                else:
                    # No forwarding. A CONNECT, alternate path, catalog mirror,
                    # or configured direct request is an unexpected trace entry.
                    reply = document({}, 403)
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

    def ask(self, route, label, *, ops='discovery models inference', error=None, tag=TAG, token=None,
            local=None, remote=None, role=None, tools='none', discovery=None, catalog=None,
            replies=(), selection=None):
        token = self.secret if token is None else token
        self.expected_token = token + '.' + tag if tag else token
        ids = (route.model, route.selector)
        mount = '/fixture/' + secrets.token_hex(6) + '/'  # No model cache alias across cases.
        self.models = 'GET', mount + 'models'
        self.inference = 'POST', mount + route.endpoint
        self.trace = []
        self.discovery = discovery or document({'revision': 1, 'providers': [{
            'id': route.provider, 'family': 'inference',
            'routes': [{'name': 'fixture-bound', 'profile': route.provider,
                        'local_prefix': mount, 'websocket': False}],
            'config': {'allowed_models': ids if remote is None else remote},
        }]})
        self.catalog = catalog or document({'data': [route.row()]})
        self.success = stream(route.reply(REPLY))
        self.replies = deque(replies)
        if selection is None:
            selection = f'providers: [{route.provider}]'
        config = f'''default_provider: {route.provider}
provider_discovery: config
providers:
  {route.provider}:
    type: {route.provider}
    model: {route.model}
    base_url: "{self.provider_url}/blocked-direct"
    api_key: "{DIRECT}"
    headers:
      X-Fixture-Direct: never-forward
    allowed_models: {json.dumps(ids if local is None else local)}
proxy:
  url: "{self.provider_url}"
  token: {json.dumps(token)}
  {selection}
'''
        if tag is not None:
            config += f'  tag: {json.dumps(tag)}\n'
        if role is not None:
            config += ('agents:\n  preferences:\n    developer:\n'
                       f'      allowed_models: {json.dumps([route.provider + ":" + x for x in role])}\n')
        self.config.write_text(config, encoding='utf-8')
        result = subprocess.run(
            [self.cli, 'ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
             '--approval', 'prompt', '--tools', tools, '-p', f'{route.provider}:{route.selector}',
             *(['@developer'] if role is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=4,
        )
        output = result.stdout + result.stderr
        assert not any(value in output for value in (self.secret, token, DIRECT, PRIVATE)), (
            label, 'private data escaped to CLI output')
        endpoints = {'discovery': DISCOVERY, 'models': self.models, 'inference': self.inference}
        seen = [op for op, *_ in self.trace]
        assert seen == [endpoints[key] for key in ops.split()], (label, seen, output)
        if seen or error is None:
            assert 'provider sdk adapter' not in output.lower(), (label, output)
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, output)
        else:
            assert result.returncode != 0 and REPLY not in output and result.stderr.strip(), (label, output)
            assert error.lower() in output.lower(), (label, output)
        assert not self.replies, (label, 'expected POST never consumed its scripted result')
        posts = []
        for op, trusted, raw, override in self.trace:
            assert trusted and all(value.encode() not in raw for value in (self.secret, token, DIRECT)), (
                label, op, 'caller scope mismatch')
            if op[0] == 'GET':
                assert not raw, (label, op, 'unexpected request body')
                continue
            body = json.loads(raw)
            assert body['model'] == route.model and body['stream'] is True
            if route.responses:
                assert 'input' in body and 'messages' not in body
                assert body['reasoning'] == {'effort': 'high', 'summary': 'auto'}
                if route.provider == 'grok':
                    assert override == route.model and body['store'] is False
                else:
                    assert 'store' not in body
                assert PROMPT in json.dumps(body['input'])
            else:
                assert 'messages' in body and 'input' not in body and body['reasoning_effort'] == 'high'
                assert PROMPT in json.dumps(body['messages'])
            posts.append(body)
        assert list(self.cli.parent.iterdir()) == [self.cli], 'only the executable may be present'
        return posts


def admission(fx):
    assert len(TAG) == 64
    for route in (GROK, CHAT, RESPONSES):
        fx.ask(route, 'omitted tag preserves existing scoped effort selection', tag=None)
        fx.ask(route, 'only adding a valid tag succeeds on the same protocol')
    fx.ask(GROK, 'duplicate proxy selection', selection='providers: [grok, grok]', ops='', error='')
    fx.ask(CHAT, 'conflicting proxy selection', selection='providers: [copilot]\n  direct: [copilot]',
           ops='', error='')
    fx.ask(GROK, 'label cannot start with punctuation', tag='-bad', ops='', error='')
    fx.ask(CHAT, 'label cannot be longer than 64 characters', tag=TAG + 'x', ops='', error='')
    fx.ask(RESPONSES, 'label cannot decorate a non-canonical token', token='synthetic-legacy-fixture',
           ops='', error='')
    tagged = fx.secret + '.already'
    fx.ask(GROK, 'existing token format passes through when no label is configured', tag=None, token=tagged)
    fx.ask(GROK, 'cannot add a second label to the existing bearer', token=tagged, ops='', error='')
    for route in (GROK, CHAT):
        # A tagged caller cannot request an unauthorized selector or use a
        # denied wire ID merely because the selector and catalog resolve to it.
        fx.ask(route, 'denied local selector before discovery', ops='',
               local=(route.model,), error='allowed_models')
        fx.ask(route, 'denied resolved ID at discovery policy', ops='discovery models',
               remote=(route.selector,), error='allowed_models')
        fx.ask(route, 'denied resolved ID at role policy', ops='discovery models',
               role=(route.selector,), error='allowed_models')
        fx.ask(route, 'same route with both IDs admitted to the role', role=(route.model, route.selector))


def terminal_failures(fx):
    error = {'error': {'message': PRIVATE + ' ' + fx.secret}}
    fx.ask(GROK, 'tagged discovery refusal cannot fall back', ops='discovery',
           discovery=document(error, 401), error='')
    fx.ask(CHAT, 'tagged catalog redirect cannot rebind', ops='discovery models',
           catalog=document(error, 307, (('Location', fx.provider_url + '/alternate/models'),)), error='')
    fx.ask(CHAT, 'tagged Chat throttling cannot retry or change route',
           replies=[document(error, 429, (('Retry-After', '0'),))], error='')
    fx.ask(RESPONSES, 'tagged Responses redirect cannot change route',
           replies=[document(error, 307, (('Location', fx.provider_url + '/alternate/responses'),))], error='')
    fx.ask(GROK, 'partially streamed tagged reply cannot replay',
           replies=[stream(resp('An unfinished fixture reply.')[:1], complete=False)], error='')


def approval(fx):
    target = fx.workspace / 'keep.txt'
    target.write_bytes(b'Keep this disposable file unchanged.\n')

    def state():
        info = target.stat()
        return target.read_bytes(), info.st_ino, info.st_mtime_ns, info.st_mode

    original = state()
    args = {'path': target.name, 'content': 'This proposal was not approved.\n'}
    for route in (GROK, CHAT):
        ident = 'call_fixture_' + secrets.token_hex(6)
        proposal = stream((rcall if route.responses else call)('write_file', args, ident))
        disabled, = fx.ask(route, 'unsolicited write with no tools enabled',
                           replies=[proposal], error='tools are disabled')
        assert not disabled.get('tools') and state() == original
        first, follow = fx.ask(route, 'tagged continuation must carry the denial, not a write',
                               ops='discovery models inference inference', tools='write_file',
                               replies=[proposal, stream(route.reply(REPLY))])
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
        assert 'interactive approval required' in denial.lower() and state() == original


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    with Controls() as fixture:
        fixture.isolate(Path(sys.argv[1]).resolve(strict=True))
        admission(fixture)
        terminal_failures(fixture)
        approval(fixture)
    print('PASS: standalone proxy tags preserve scoped admission, terminal failure and tool approval')
