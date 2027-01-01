#!/usr/bin/env python3
"""Exercise a copied CLI on a named OpenCode Go mount, with real local effects.

Run with: python3 -B tests/opencode/test_named_pinned_journey.py /absolute/path/to/term-llm
The peers are synthetic; this does not verify any live service.
"""

from collections import deque
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content, tool_names
from scoped_parity import check_public, public_origin
from edit_fixture import EditPty
from opencode_fixture import answer, call, gem, msg, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_grok_journey import FixtureHandler, egress_sink


FAMILY = 'opencode-go'
PROFILE = 'opencode-lab'
DISCOVERY = '/_proxy/client/v2/providers'
READ_ARGS = {'path': 'journey-note.txt', 'start_line': 2, 'end_line': 2}


@dataclass(frozen=True)
class Route:
    model: str
    suffix: str
    npm: str
    turns: str
    encode: object


DEEPSEEK = Route('deepseek-v4.1-flash', 'chat/completions', '@ai-sdk/openai-compatible', 'messages', answer)
LUNA = Route('gpt-6-luna', 'responses', '@ai-sdk/openai', 'input', resp)
ARGON = Route('gemini-4-argon', 'gemini/models/gemini-4-argon:streamGenerateContent?alt=sse',
              '@ai-sdk/google', 'contents', gem)
HAIKU = Route('claude-haiku-5-5', 'messages/v1/messages', '@ai-sdk/anthropic', 'messages', msg)


class Journey(Fixture):
    def __init__(self, source, route, sink, mirror):
        super().__init__()
        self.source, self.route, self.sink, self.mirror = source, route, sink, mirror
        self.mount = f'/delegate/{uuid4().hex}/selected/'
        self.trace, self.bodies, self.pending = [], [], deque()
        self.local_trap = 'synthetic-direct-' + uuid4().hex

    def _setup(self, root):
        super()._setup(root)
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        self.only_cli()
        self.env.update(PATH=str(bindir), NO_COLOR='1', TERM='xterm-256color',
                        NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.mirror)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.config.write_text(f'''default_provider: {PROFILE}
provider_discovery: config
providers:
  {PROFILE}:
    type: {FAMILY}
    model: {self.route.model}
    allowed_models: [{self.route.model}]
    base_url: "{self.provider_url}/direct-trap"
    api_key: "{self.local_trap}"
proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{PROFILE}]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    @property
    def selector(self):
        return f'{PROFILE}:{self.route.model}'

    def discovery(self):
        # The same provider family and model on tempting earlier rows do not
        # change the configured, authorized provider ID or mount.
        return {'revision': 1, 'providers': [
            {'id': key, 'family': 'inference',
             'config': {'type': FAMILY, 'allowed_models': [self.route.model]},
             'routes': [{'name': key, 'profile': FAMILY, 'local_prefix': mount, 'websocket': False}]}
            for key, mount in ((FAMILY, '/wrong/canonical/'), ('other-lab', '/wrong/neighbor/'),
                               (PROFILE, self.mount))]}

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route_request(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    post = request == ('POST', fx.mount + fx.route.suffix)
                    auth = 'X-Api-Key' if post and fx.route is HAIKU else 'Authorization'
                    credential = fx.token if auth == 'X-Api-Key' else 'Bearer ' + fx.token
                    assert self.headers.get_all(auth) == [credential], 'incorrect scoped credential'
                    assert fx.local_trap not in str(self.headers), 'sent the configured direct key'
                    assert not any(key in self.headers for key in ('Proxy-Authorization', 'Cookie'))
                    if request == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                        return
                    assert self.headers.get('X-OpenCode-Client') == 'term-llm'
                    session = self.headers.get('X-OpenCode-Session', '').strip()
                    assert session, 'missing scoped attribution'
                    if request == ('GET', fx.mount + 'models'):
                        self.doc(200, {'data': [{'id': fx.route.model}]})
                        return
                    assert post and fx.pending, 'unexpected inference request or wrong mount'
                    if fx.route is ARGON:
                        assert self.headers.get_all('X-Goog-Api-Key') == [fx.token]
                    if fx.route is HAIKU:
                        assert self.headers.get('Anthropic-Version')
                    assert self.headers.get_content_type() == 'application/json'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024, 'invalid request size'
                    body = json.loads(self.rfile.read(size))
                    assert isinstance(body, dict)
                    fx.no_secrets(json.dumps(body))
                    fx.bodies.append((session, body))
                    events = fx.pending.popleft()
                    chunks = [((f'event: {row["type"]}\n' if fx.route is LUNA or fx.route is HAIKU else '')
                               + 'data: ' + json.dumps(row, ensure_ascii=False) + '\n\n').encode()
                              for row in events]
                    if fx.route is not ARGON and fx.route is not HAIKU:
                        chunks.append(b'data: [DONE]\n\n')
                    self.reply(200, 'text/event-stream', chunks)
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route_request

        return Peer

    def no_secrets(self, text):
        assert self.token not in text and self.local_trap not in text, 'fixture credential leaked'

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=7)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def verify(self, count):
        self.assert_clean()
        self.only_cli()
        assert not self.pending and len(self.bodies) == count, (self.route.model, self.trace)
        assert self.trace == [('GET', DISCOVERY), ('GET', self.mount + 'models'),
                              *[('POST', self.mount + self.route.suffix)] * count], self.trace
        assert len({session for session, _ in self.bodies}) == 1, 'tool turn lost its scoped session'
        for _, body in self.bodies:
            assert self.route.turns in body, 'wrong protocol body'
            if self.route is ARGON:
                assert 'model' not in body, 'Gemini model must be in the scoped URL'
            else:
                assert body.get('model') == self.route.model and body.get('stream') is True
            if self.route is LUNA:
                assert body.get('store') is False and 'previous_response_id' not in body
        return [body for _, body in self.bodies]


@contextmanager
def isolated(source, route):
    # Metadata names wire families, not which aliases are admitted. The
    # authoritative list above serves only the selected named route.
    metadata = {FAMILY: {'models': {route.model: {'id': route.model,
                'provider': {'npm': route.npm}, 'limit': {'output': 4096}}}}}
    with egress_sink() as (sink, blocked), public_origin(metadata) as (mirror, public), \
            Journey(source, route, sink, mirror) as fx:
        yield fx, public
        assert not blocked, 'attempted external fallback'
        check_public(public, fx.token)
        fx.no_secrets(str(public[0][2]))


def prompt_text(body, route):
    user, = [turn for turn in body[route.turns] if turn.get('role') == 'user']
    if route is ARGON:
        return ''.join(part['text'] for part in user['parts'])
    return text_content(user)


def ask(source, route, *, read=False):
    with isolated(source, route) as (fx, public):
        note = fx.workspace / READ_ARGS['path']
        witness = 'only this line 雪 ' + uuid4().hex
        outside = 'unrequested lines ' + uuid4().hex
        original = f'{outside}\n{witness}\n{outside}\n'
        note.write_text(original, encoding='utf-8')
        prompt = (f'Read line two from {note.name}. ' if read else 'Return a plain answer. ') + uuid4().hex
        reply = 'Scoped stream complete: café ' + uuid4().hex
        call_id = 'call_read_' + uuid4().hex
        if read:
            fx.pending.append(call('read_file', READ_ARGS, call_id))
        fx.pending.append(route.encode(reply))
        # DeepSeek also exercises the configured named default, not only -p.
        selector = [] if read else ['-p', fx.selector]
        with watch_effect(note, opens=True) as drain:
            result = fx.run('ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
                            '--approval', 'prompt', '--tools', 'read_file' if read else 'none',
                            *selector, prompt)
            opened = drain()
        assert result.returncode == 0 and result.stdout.strip() == reply, (route.model, fx.trace, result.stderr)
        first, *followups = fx.verify(2 if read else 1)
        assert prompt_text(first, route) == prompt and witness not in json.dumps(first, ensure_ascii=False)
        assert prompt not in str(public[0][2])
        if read:
            assert opened and all(mask == 0x20 for mask in opened), 'expected actual file access without a write'
            follow, = followups
            assert tool_names(first) == tool_names(follow) == {'read_file', 'manage_workspace'}
            assert follow['messages'][:-2] == first['messages'], 'continuation lost the original turn'
            assert receipt(follow['messages'], call_id, 'read_file', READ_ARGS).rstrip('\n') == f'2: {witness}'
            assert outside not in json.dumps(follow, ensure_ascii=False)
        else:
            assert not opened and not first.get('tools'), 'unexpected tool access on a tool-free turn'
        assert note.read_text(encoding='utf-8') == original


def exec_preview(source):
    with isolated(source, DEEPSEEK) as (fx, public):
        marker = 'must-not-run-' + uuid4().hex
        command = 'printf fixture > ' + marker
        prompt = 'Suggest one marker command.'
        refused = fx.run('exec', '-p', fx.selector, prompt)
        assert refused.returncode != 0 and not refused.stdout and not fx.trace and not public, refused.stderr
        fx.pending.append(call('suggest_commands', {'suggestions': [
            {'command': command, 'explanation': 'Preview the command', 'likelihood': 9}]}))
        printed = fx.run('exec', '--print-only', '-n', '1', '-p', fx.selector, prompt)
        assert printed.returncode == 0 and printed.stdout == command + '\n', printed.stderr
        body, = fx.verify(1)
        assert tool_names(body) == {'suggest_commands'} and prompt in prompt_text(body, DEEPSEEK)
        assert not (fx.workspace / marker).exists(), 'printed command ran'


def edit_preview(source, decision):
    with isolated(source, LUNA) as (fx, _):
        target = fx.workspace / TARGET
        target.write_text(BEFORE, encoding='utf-8')
        target.chmod(0o640)
        original = target.stat()
        args = [fx.binary, 'edit', '--no-session', '-p', fx.selector, '-f', TARGET, REQUEST]
        fx.pending.append(resp(PROPOSAL))
        with watch_effect(target) as drain:
            if decision is None:
                result = fx.run(*args[1:], '--dry-run')
                assert result.returncode == 0 and result.stdout == EXPECTED_DIFF, result.stderr
                assert not drain(), 'dry run wrote before presenting the diff'
            else:
                with closing(EditPty(args, fx.workspace, fx.env, 32, 120)) as tty:
                    tty.expect('Apply? y/n (Esc declines)')
                    assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
                    assert not drain() and target.read_text(encoding='utf-8') == BEFORE, 'edited before approval'
                    tty.send(decision)
                    code, output = tty.finish()
                    assert code == (0 if decision == b'y' else 2), output
                    fx.no_secrets(output.decode('utf-8', errors='replace'))
                assert bool(drain()) == (decision == b'y'), 'unexpected edit filesystem effect'
        body, = fx.verify(1)
        assert not body.get('tools') and not body.get('tool_choice')
        request = json.loads(prompt_text(body, LUNA))
        assert (request['target'], request['request'], request['snapshot']) == (TARGET, REQUEST, BEFORE)
        expected = BEFORE.replace('status: draft', 'status: reviewed') if decision == b'y' else BEFORE
        assert target.read_text(encoding='utf-8') == expected
        current = target.stat()
        assert current.st_mode == original.st_mode
        if decision != b'y':
            assert (current.st_ino, current.st_mtime_ns) == (original.st_ino, original.st_mtime_ns)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    plain = Route('fixture-' + uuid4().hex, DEEPSEEK.suffix, DEEPSEEK.npm, DEEPSEEK.turns, answer)
    for route in (DEEPSEEK, LUNA, ARGON, HAIKU, plain):
        ask(binary, route, read=route is DEEPSEEK)
    exec_preview(binary)
    for decision in (None, b'n', b'y'):
        edit_preview(binary, decision)
    print('PASS: copied CLI on scoped named OpenCode Go mount; four pinned routes, dynamic control, real read, print-only exec and explicit edit approval (loopback only)')
