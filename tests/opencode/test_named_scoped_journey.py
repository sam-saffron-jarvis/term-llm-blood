#!/usr/bin/env python3
"""Run two named, delegated OpenCode Go routes with the standalone executable."""

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, tool_names
from scoped_parity import check_public, public_origin
from opencode_fixture import answer, call, resp


FAMILY = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
ARGS = {'path': 'observation-scoped.txt', 'start_line': 2, 'end_line': 2}


@dataclass(frozen=True)
class Route:
    key: str
    mount: str
    model: str
    operation: str
    direct_key: str

    @property
    def selector(self):
        return self.model + '-high' if self.operation == 'responses' else self.model

    @property
    def allowed(self):
        return list(dict.fromkeys((self.model, self.selector)))


class Journey(Fixture):
    def __init__(self, source):
        super().__init__()
        self.source = source
        nonce = uuid4().hex
        self.chat = Route('lab-chat', f'/fixture/{nonce}/first/', 'lab-model-blue-74',
                          'chat/completions', 'synthetic-chat-only-' + nonce)
        self.responses = Route('lab_review', f'/fixture/{nonce}/second/', 'lab-model-green-74',
                               'responses', 'synthetic-responses-only-' + nonce)
        self.canonical = Route(FAMILY, f'/fixture/{nonce}/canonical/', 'lab-model-amber-74',
                               'chat/completions', 'synthetic-canonical-only-' + nonce)
        self.routes = (self.canonical, self.responses, self.chat)
        self.env_key = 'synthetic-environment-only-' + nonce
        self.active = None
        self.trace, self.bodies, self.replies = [], [], []
        self.call_id = 'call_' + uuid4().hex
        self.witness = 'fixture line two 雪 ' + uuid4().hex
        self.outside = 'unrequested line ' + uuid4().hex

    def _setup(self, root):
        super()._setup(root)
        self.note = self.workspace / ARGS['path']
        self.original = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.original, encoding='utf-8')
        private_bin = root / 'bin'
        private_bin.mkdir(mode=0o700)
        self.binary = private_bin / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.only_cli()
        self.env.update(PATH=str(private_bin), NO_COLOR='1', NO_PROXY='127.0.0.1',
                        no_proxy='127.0.0.1', OPENCODE_API_KEY=self.env_key)
        config = [f'default_provider: {self.chat.key}', 'provider_discovery: config', 'providers:']
        for route in self.routes:
            config += [f'  {route.key}:', f'    type: {FAMILY}', f'    model: {route.model}',
                       f'    allowed_models: {json.dumps(route.allowed)}',
                       f'    base_url: "{self.provider_url}/blocked-direct/{route.key}"',
                       f'    api_key: "{route.direct_key}"']
        config += ['proxy:', f'  url: "{self.provider_url}"', f'  token: "{self.token}"',
                   f'  providers: [{self.chat.key}, {self.responses.key}]', '',
                   'skills:', '  enabled: false', '']
        self.config.write_text('\n'.join(config), encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'expected only the copied CLI, no SDK'

    @property
    def secrets(self):
        return self.token, self.env_key, *(route.direct_key for route in self.routes)

    def discovery(self):
        # Names, profile type and mount are separate. Advertising the canonical
        # provider first cannot select its route or supply the selected policy.
        return {'revision': 1, 'providers': [
            {'id': route.key, 'family': 'inference',
             'config': {'type': FAMILY, 'allowed_models': route.allowed},
             'routes': [{'name': 'mount-' + route.key, 'profile': FAMILY,
                         'local_prefix': route.mount, 'websocket': False}]}
            for route in self.routes]}

    def catalog(self):
        # No aliases in public metadata, nor an endpoint URL to contact.
        return {FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': {
            self.chat.model: {'id': self.chat.model,
                              'provider': {'npm': '@ai-sdk/openai-compatible'}},
            self.responses.model: {'id': self.responses.model, 'provider': {'npm': '@ai-sdk/openai'},
                                   'reasoning_options': [{'type': 'effort', 'values': ['low', 'high']}]},
        }}}

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def send(self, code, media, chunks):
                self.send_response(code)
                self.send_header('Content-Type', media)
                self.send_header('Content-Length', str(sum(map(len, chunks))))
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def route(self):
                operation = self.command, self.path
                fx.trace.append(operation)
                try:
                    route = fx.active
                    assert route is not None, 'no active fixture turn'
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'wrong proxy auth'
                    assert all(secret not in str(self.headers) for secret in fx.secrets[1:]), 'wrong key custody'
                    assert not any(h in self.headers for h in ('Cookie', 'Proxy-Authorization', 'X-Api-Key'))
                    if operation == ('GET', DISCOVERY):
                        self.send(200, 'application/json', [json.dumps(fx.discovery()).encode()])
                        return
                    assert self.headers.get('X-OpenCode-Client') == 'term-llm'
                    assert self.headers.get('X-OpenCode-Session', '').strip(), 'missing scoped session'
                    if operation == ('GET', route.mount + 'models'):
                        self.send(200, 'application/json', [json.dumps({'data': [{'id': route.model}]}).encode()])
                        return
                    assert operation == ('POST', route.mount + route.operation), 'wrong inference mount or protocol'
                    assert self.headers.get_content_type() == 'application/json'
                    size = int(self.headers.get('Content-Length', '0'))
                    assert 0 < size <= 1024 * 1024, 'unexpected request size'
                    fx.bodies.append((self.headers['X-OpenCode-Session'], json.loads(self.rfile.read(size))))
                    assert fx.replies, 'extra inference request'
                    events = fx.replies.pop(0)
                    chunks = [((f'event: {row["type"]}\n' if route.operation == 'responses' else '')
                               + 'data: ' + json.dumps(row, ensure_ascii=False) + '\n\n').encode()
                              for row in events]
                    self.send(200, 'text/event-stream', [*chunks, b'data: [DONE]\n\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    self.send(403, 'application/json', [b'{"error":"local fixture only; no forwarding"}'])

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

        return Peer

    def ask(self, route, mirror, tools, prompt, replies):
        self.active = route
        self.trace.clear()
        self.bodies.clear()
        self.replies[:] = replies
        # First ask resolves the named default in YAML; second uses an explicit
        # provider:selector. Both use exactly the same config and private home.
        selector = [] if route is self.chat else ['-p', f'{route.key}:{route.selector}']
        result = subprocess.run(
            [str(self.binary), 'ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
             '--approval', 'prompt', '--tools', tools, *selector, prompt],
            env=dict(self.env, OPENCODE_CATALOG_BASE_URL=mirror), cwd=self.workspace,
            stdin=subprocess.DEVNULL, text=True, encoding='utf-8', capture_output=True, timeout=12,
        )
        assert not any(value in result.stdout + result.stderr for value in (*self.secrets, self.outside)), (
            'unexpected private fixture data in CLI output')
        self.assert_clean()
        assert self.trace == [('GET', DISCOVERY), ('GET', route.mount + 'models'),
                              *[('POST', route.mount + route.operation)] * len(replies)], (
            route.key, self.trace, result.returncode, result.stderr)
        assert not self.replies and len(self.bodies) == len(replies), 'missing scripted inference request'
        assert all(session == self.bodies[0][0] for session, _ in self.bodies), 'split scoped tool session'
        for _, body in self.bodies:
            raw = json.dumps(body, ensure_ascii=False)
            assert body['model'] == route.model and body['stream'] is True
            assert not any(secret in raw for secret in (*self.secrets, self.outside)), 'unexpected payload data'
        assert result.returncode == 0, result.stderr
        self.only_cli()
        return result


def user_text(body, field):
    user, = [message for message in body[field] if message.get('role') == 'user']
    content = user['content']
    return content if isinstance(content, str) else ''.join(part['text'] for part in content)


def main(source):
    with Journey(source) as fx, public_origin(fx.catalog()) as (mirror, public):
        read_prompt = f'Read line two of {ARGS["path"]}. Case {uuid4().hex}.'
        read_reply = 'Read completed: café ' + uuid4().hex
        tool_step = call('read_file', ARGS, fx.call_id)
        final_chat = answer(read_reply)
        with watch_effect(fx.note, opens=True) as hits:
            result = fx.ask(fx.chat, mirror, 'read_file', read_prompt, [tool_step, final_chat])
            effects = hits()
        assert result.stdout.strip() == read_reply, result.stdout
        assert effects and all(mask == 0x20 for mask in effects), 'expected an actual read and no file writes'
        first, follow = [body for _, body in fx.bodies]
        for body in (first, follow):
            assert user_text(body, 'messages') == read_prompt
            assert 'input' not in body and tool_names(body) == {'read_file', 'manage_workspace'}
        assert fx.witness not in json.dumps(first, ensure_ascii=False), 'file sent before tool use'
        assert follow['messages'][:-2] == first['messages'], 'lost original messages on tool follow-up'
        assert receipt(follow['messages'], fx.call_id, 'read_file', ARGS).rstrip('\n') == f'2: {fx.witness}'
        check_public(public, fx.token)
        assert not any(value in str(public[0][2]) for value in (*fx.secrets, read_prompt))

        public.clear()
        review_prompt = 'Use the selected high effort route. Case ' + uuid4().hex
        chunks = ('Review completed: 雪 ', uuid4().hex)
        delta, done = resp(''.join(chunks))
        done['response']['output'] = []  # The visible answer must come from the stream deltas.
        final_responses = [{**delta, 'delta': chunk} for chunk in chunks] + [done]
        with watch_effect(fx.note, opens=True) as hits:
            result = fx.ask(fx.responses, mirror, 'none', review_prompt, [final_responses])
            assert not hits(), 'no file access allowed on the tool-free turn'
        assert result.stdout.strip() == ''.join(chunks), result.stdout
        (_, body), = fx.bodies
        assert user_text(body, 'input') == review_prompt and not body.get('tools')
        assert {'messages', 'reasoning_effort', 'previous_response_id'}.isdisjoint(body)
        assert body['store'] is False and body['reasoning']['effort'] == 'high'
        assert fx.witness not in json.dumps(body, ensure_ascii=False), 'another turn leaked workspace data'
        check_public(public, fx.token)
        assert not any(value in str(public[0][2]) for value in (*fx.secrets, review_prompt))
        assert fx.note.read_text(encoding='utf-8') == fx.original
    print('PASS: standalone delegated OpenCode Go aliases; scoped Chat read replay and Responses high (loopback)')


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    main(Path(sys.argv[1]))
