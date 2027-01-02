#!/usr/bin/env python3
"""Combined scalar models and proxy tag: shared policy on copied CLI, local peers only."""

from collections import deque
from contextlib import closing
import json
from pathlib import Path
import secrets
from shutil import copy2
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import answer, call, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_controls import Catalog, PUBLIC
from test_scoped_shared import Handler, tool_events, wire


PROVIDER = 'opencode-go'
MODEL = 'continuity-worker'
OTHER = 'continuity-alternate'
PIN = f'{PROVIDER}:{MODEL}'
TAG = 'lab-8j.repeated'
MOUNT = '/fixture/continuity'
DISCOVERY = '/_proxy/client/v2/providers'
AVAILABILITY = MOUNT + '/models'
RESPONSES = MOUNT + '/responses'
CHAT = MOUNT + '/chat/completions'
RESOLVE = [('GET', DISCOVERY), ('GET', AVAILABILITY)]


class Combined(Fixture):
    def _setup(self, root):
        self.trace = []
        self.pending = deque()
        self.admitted = [MODEL, OTHER]
        self.scope_token = 'sk-tlp-' + secrets.token_hex(32)
        self.scoped_bearer = self.scope_token + '.' + TAG
        super()._setup(root)

    def configure(self, source, public):
        self.public = public
        standalone = self.root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(source, self.binary)
        assert not self.binary.samefile(source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata')
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    model: {OTHER}
    models: [{MODEL}, {OTHER}]
    allowed_models: [{MODEL}, {OTHER}]
    base_url: {self.provider_url}/unused-direct
proxy:
  url: {self.provider_url}
  token: {self.scope_token}
  tag: {TAG}
  providers: [{PROVIDER}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def catalog(self, path):
        npm = '@ai-sdk/openai' if path == RESPONSES else '@ai-sdk/openai-compatible'
        self.public.body = json.dumps({PROVIDER: {'models': {
            MODEL: {'id': MODEL, 'provider': {'npm': npm}},
            OTHER: {'id': OTHER, 'provider': {'npm': '@ai-sdk/openai-compatible'}},
        }}}).encode()

    def _handler(self):
        fx = self

        class Scoped(Handler):
            def record(self, body=None):
                headers = super().record(fx.trace, body)
                return headers.get('authorization') == ['Bearer ' + fx.scoped_bearer]

            def unexpected(self):
                self.record()
                return self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = unexpected

            def do_GET(self):
                if not self.record():
                    return self.deny()
                if self.path == DISCOVERY:
                    return self.doc({'revision': 1, 'providers': [
                        {'id': PROVIDER, 'family': 'inference',
                         'routes': [{'name': PROVIDER, 'profile': PROVIDER,
                                     'local_prefix': MOUNT + '/', 'websocket': False}],
                         'config': {'allowed_models': fx.admitted}},
                    ]})
                if self.path == AVAILABILITY:
                    return self.doc({'data': [{'id': MODEL}, {'id': OTHER}]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1048576 else None
                except (ValueError, OSError):
                    body = None
                if (not self.record(body) or not isinstance(body, dict) or body.get('model') != MODEL
                        or not fx.pending or self.path != fx.pending[0][0]):
                    return self.deny()
                path, rows = fx.pending.popleft()
                self.reply(200, wire(rows, responses=path == RESPONSES), 'text/event-stream')

        return Scoped

    def take(self, path, *, resolve=True, pending=0, session=None):
        routes = [(verb, uri) for verb, uri, _, _ in self.trace]
        assert routes == (RESOLVE if resolve else []) + [('POST', path)], routes
        assert len(self.pending) == pending, routes
        if resolve:
            [(verb, uri, headers, content)] = self.public.requests
            assert (verb, uri) == PUBLIC and not content
            assert not {'authorization', 'proxy-authorization', 'x-api-key', 'x-goog-api-key',
                        'session_id', 'cookie'} & headers.keys()
            assert not any(key.startswith('x-opencode-') for key in headers)
            assert self.scope_token not in json.dumps(headers)
        else:
            assert not self.public.requests
        for _, _, headers, _ in self.trace:
            assert headers['authorization'] == ['Bearer ' + self.scoped_bearer]
        _, _, headers, body = self.trace[-1]
        self.attribution, = headers['x-opencode-session']
        assert self.attribution and (not session or self.attribution == session)
        assert body['model'] == MODEL and body['stream'] is True
        assert self.scope_token not in json.dumps(body)
        if path == RESPONSES:
            assert 'input' in body and body['store'] is False
            assert {'messages', 'previous_response_id'}.isdisjoint(body)
        else:
            assert 'messages' in body and 'input' not in body
        self.trace.clear()
        self.public.requests.clear()
        return body

    def assert_idle(self):
        assert not self.trace and not self.public.requests and not self.pending

    def assert_clean(self):
        super().assert_clean()
        self.assert_idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def conversation(body):
    history = body['input'] if 'input' in body else body['messages']
    return [(item['role'], item['content'] if isinstance(item['content'], str) else
             ''.join(part.get('text', '') for part in item['content'])) for item in history
            if item.get('role') in ('user', 'assistant') and item.get('content')]


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    draft, approved, denied = 'name: draft\n', 'name: approved\n', 'name: denied\n'
    target.write_text(draft, encoding='utf-8')
    plan = (
        ('Approve the first marker change.', 'First marker applied.', draft, approved, b'y'),
        ('Consider a second marker change.', 'Second marker declined.', approved, denied, b'n'),
    )
    args = [str(fx.binary), 'chat', '-p', PIN, '--no-session',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), args, fx.env, fx.workspace, 34, 160)) as tty:
        tty.expect_idle(timeout=5)
        for index, (prompt, reply, original, replacement, decision) in enumerate(plan):
            fx.catalog(RESPONSES)
            tool_id = f'call_edit_{index}'
            tool_args = dict(path=target.name, old_text=original.strip(), new_text=replacement.strip())
            fx.pending.extend(((RESPONSES, tool_events('edit_file', tool_args, tool_id)), (RESPONSES, resp(reply))))
            tty.send((prompt + '\r').encode())
            tty.expect('y/n', timeout=5)
            screen = tty.screen()
            assert 'Allow edit_file?' in screen and target.name in screen, screen
            assert target.read_text(encoding='utf-8') == original
            history.append(('user', prompt))
            # Current chat keeps its launch binding between user turns;
            # don't require that optimization for new user turns.
            resolve = index == 0 or len(fx.trace) > 1
            first = fx.take(RESPONSES, resolve=resolve, pending=1)
            attribution = fx.attribution
            assert conversation(first) == history
            # Change metadata after approval starts: this continuation must
            # keep its bound protocol.
            fx.catalog(CHAT)
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(RESPONSES, resolve=False, session=attribution)
            invoke, receipt = follow['input'][-2:]
            assert invoke['call_id'] == receipt['call_id'] == tool_id
            assert invoke['name'] == 'edit_file' and json.loads(invoke['arguments']) == tool_args
            assert receipt['type'] == 'function_call_output'
            output = receipt['output']
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == replacement
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == original
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
    fx.assert_idle()


def web_journey(fx):
    sid = previous = ''
    history = []
    startup = ('-p', PIN)
    with (fx.serve(fx.binary, profile=False, extra=startup) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        commands = ((RESPONSES, 'Remember teal.', 'Noted teal.'), (CHAT, 'Which color?', 'Teal.'))
        for path, prompt, reply in commands:
            fx.catalog(path)
            denied, key = request_body('', 'Reject the alternate selector.', previous=previous)
            # OTHER is locally and remotely allowed but not this server's startup pin.
            denied.update(provider=PROVIDER, model=OTHER)
            with http(server, fx, 'POST', '/v1/responses', body=denied, sid=sid, request_id=key) as response:
                assert response.status == 400, response.status
            fx.assert_idle()

            if previous:
                # Same startup pin was successful, but its current delegated
                # authorization has been revoked; do not reach inference.
                fx.admitted = [OTHER]
                data, key = request_body('', 'Reject the revoked fixture model.', previous=previous)
                with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
                    failed = finish(events(response), 'response.failed')
                    assert not text_of(failed)
                [(verb, uri, headers, payload)] = fx.trace
                assert (verb, uri) == ('GET', DISCOVERY) and payload is None
                assert headers['authorization'] == ['Bearer ' + fx.scoped_bearer]
                fx.trace.clear()
                fx.assert_idle()
                fx.admitted = [MODEL, OTHER]
                history.append(('user', 'Reject the revoked fixture model.'))

            data, key = request_body('', prompt, previous=previous)
            if previous:
                data.update(provider=PROVIDER, model=MODEL)
            fx.pending.append((path, resp(reply) if path == RESPONSES else answer(reply)))
            with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or sid == new_sid) and rid and previous != rid
                assert text_of(result) == reply
                assert result[-1]['response']['id'] == rid and result[-1]['response']['model'] == MODEL
                sid, previous = new_sid, rid
            body = fx.take(path)
            history.append(('user', prompt))
            assert conversation(body) == history
            assert not body.get('tools') and 'tool_choice' not in body
            history.append(('assistant', reply))

        fx.pending.append((CHAT, call('read_file', {'path': fx.read_path.name}, 'call_web_read')))
        data, key = request_body('', 'Do not open the fixture file.', previous=previous)
        with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
            refused = finish(events(response), 'response.failed')
            assert not any(e['type'].startswith(('response.approval.', 'response.tool_exec.')) for e in refused)
        body = fx.take(CHAT)
        assert not body.get('tools') and not opened()


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    old = target.stat()
    fx.catalog(RESPONSES)
    args = ['edit', '--no-session', '-p', PIN, '-f', TARGET, REQUEST]

    def unchanged():
        stat = target.stat()
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (stat.st_ino, stat.st_mtime_ns, stat.st_mode) == (old.st_ino, old.st_mtime_ns, old.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.pending.append((RESPONSES, resp(PROPOSAL)))
        with closing(EditPty([fx.binary, *args], fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take(RESPONSES)
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body)
            assert role == 'user' and json.loads(content)['snapshot'] == BEFORE
            tty.send(decision)
            code, raw = tty.finish()
            assert code == expected and fx.scope_token.encode() not in raw
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == old.st_mode


def check(binary):
    with Catalog().listen() as public, Combined() as fx:
        fx.configure(binary, public)
        chat_journey(fx)
        web_journey(fx)
        edit_journey(fx)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: standalone combined options preserve per-turn approval, scoped continuation, Web pin and edit confirmation')
