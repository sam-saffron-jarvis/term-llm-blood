#!/usr/bin/env python3
"""Named provider isolation in copied-CLI Web, PTY, exec, and edit journeys."""

from collections import deque
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
from secrets import token_hex
from shutil import copy2
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, tool_names
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import answer, call, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire


DISCOVERY = '/_proxy/client/v2/providers'
TAG = 'Lab.shared-8o_1'


@dataclass(frozen=True)
class Route:
    name: str
    kind: str
    model: str
    endpoint: str = '/responses'
    effort: str = ''

    @property
    def selector(self):
        return f'{self.model}-{self.effort}' if self.effort else self.model

    @property
    def pin(self):
        return f'{self.name}:{self.selector}'

    @property
    def allowed(self):
        return list(dict.fromkeys((self.model, self.selector)))

    @property
    def mount(self):
        return '/fixture/shared/' + self.name


WEB = Route('forecast-west', 'grok', 'grok-4.6', effort='high')
WEB_NEARBY = Route('forecast-east', WEB.kind, WEB.model, effort=WEB.effort)
WEB_BUILTIN = Route('grok', WEB.kind, WEB.model, effort=WEB.effort)
CHAT = Route('workbench-chat', 'copilot', 'gpt-4.1', '/chat/completions')
EDIT = Route('workbench-edit', CHAT.kind, 'gpt-5.4')
COPILOT_BUILTIN = Route('copilot', CHAT.kind, CHAT.model, CHAT.endpoint)
ROUTES = (WEB_NEARBY, WEB_BUILTIN, COPILOT_BUILTIN, EDIT, CHAT, WEB)


class Shared(Fixture):
    def __init__(self, binary):
        super().__init__()
        self.source = binary
        self.trace, self.replies = [], deque()
        self.tag = TAG
        self.revision = 1
        self.grants = {route.name: route.allowed for route in ROUTES}
        self.caller = 'sk-tlp-' + token_hex(32)
        self.inactive = 'synthetic-inactive-' + token_hex(16)

    def _setup(self, root):
        super()._setup(root)
        bindir = root / 'standalone'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        # Fixture funnels outbound HTTP proxies to our denying numeric-loopback peer.
        self.env.update(PATH=str(bindir), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/blocked-public')
        self.configure()

    def configure(self):
        profiles = ''.join(f'''  {route.name}:
    type: {route.kind}
    model: {route.model}
    allowed_models: {json.dumps(route.allowed)}
    base_url: {self.provider_url}/inactive/{route.name}
''' for route in ROUTES)
        names = json.dumps([route.name for route in ROUTES])
        tag = f'  tag: "{self.tag}"\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {WEB.name}
provider_discovery: config
providers:
{profiles}  inactive-neighbor:
    type: openai_compatible
    model: {CHAT.model}
    api_key: {self.inactive}
    base_url: {self.provider_url}/inactive/direct
proxy:
  url: {self.provider_url}
  token: "{self.caller}"
{tag}  providers: {names}
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    @property
    def auth(self):
        return 'Bearer ' + self.caller + ('.' + self.tag if self.tag else '')

    def _handler(self):
        fx = self

        class Peer(Handler):
            def authorized(self, body=None):
                headers = self.record(fx.trace, body)
                return (headers.get('authorization') == [fx.auth]
                        and not {'proxy-authorization', 'x-api-key', 'cookie'} & headers.keys())

            def unexpected(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = unexpected

            def do_GET(self):
                if not self.authorized():
                    return self.deny()
                if self.path == DISCOVERY:
                    return self.doc({'revision': fx.revision, 'providers': [
                        {'id': route.name, 'family': 'inference',
                         'routes': [{'name': route.name, 'profile': route.kind,
                                     'local_prefix': route.mount + '/', 'websocket': False}],
                         'config': {'allowed_models': fx.grants[route.name]}}
                        for route in ROUTES]})
                for route in ROUTES:
                    if self.path == route.mount + '/models':
                        return self.doc({'data': [{
                            'id': route.model, 'api_backend': 'responses',
                            'reasoning_efforts': [{'value': route.effort or 'high'}],
                            'vendor': 'OpenAI', 'model_picker_enabled': True,
                            'capabilities': {'type': 'chat'},
                            'supported_endpoints': [route.endpoint],
                        }]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if not self.authorized(body) or not isinstance(body, dict) or not fx.replies:
                    return self.deny()
                route, rows = fx.replies[0]
                if (self.path != route.mount + route.endpoint or body.get('model') != route.model
                        or body.get('stream') is not True):
                    return self.deny()
                fx.replies.popleft()
                self.reply(200, wire(rows, responses=route.endpoint == '/responses'), 'text/event-stream')

        return Peer

    def no_secrets(self, value):
        if isinstance(value, bytes):
            value = value.decode(errors='replace')
        assert not any(key in value for key in (self.caller, self.inactive, self.token)), 'fixture auth leaked'

    def take(self, route, *, discover=True, catalog=False, posted=True, pending=0):
        rows, self.trace = self.trace, []
        paths = [(method, uri) for method, uri, _, _ in rows]
        expected = [('GET', DISCOVERY)] if discover else []
        models = ('GET', route.mount + '/models')
        if catalog or models in paths:
            assert discover, 'follow-up must use the same binding'
            expected.append(models)
        if posted:
            expected.append(('POST', route.mount + route.endpoint))
        assert paths == expected and len(self.replies) == pending, (paths, expected)
        for _, _, headers, body in rows:
            assert headers.get('authorization') == [self.auth]
            assert not {'proxy-authorization', 'x-api-key', 'cookie'} & headers.keys()
            self.no_secrets(json.dumps(body))
        if not posted:
            return None
        _, _, headers, body = rows[-1]
        key = 'input' if route.endpoint == '/responses' else 'messages'
        other_key = 'messages' if key == 'input' else 'input'
        assert key in body and other_key not in body
        assert body['model'] == route.model and body['stream'] is True
        if route.effort:
            assert body['reasoning']['effort'] == route.effort and body['store'] is False
            assert headers['x-grok-model-override'] == [route.model]
            assert body['prompt_cache_key'] and headers['x-grok-session-id'] == [body['prompt_cache_key']]
        return body

    def idle(self):
        assert not self.trace and not self.replies, [(method, uri) for method, uri, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]

    def run(self, *args):
        proc = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(proc.stdout + proc.stderr)
        return proc


def conversation(items):
    out = []
    for item in items:
        content = item.get('content')
        if item.get('role') in ('user', 'assistant') and content:
            out.append((item['role'], content if isinstance(content, str) else
                        ''.join(part['text'] for part in content)))
    return out


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', WEB.pin)) as server,
          watch_effect(fx.read_path, opens=True) as read):
        def post(prompt, *, provider=None, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            if provider is not None:
                data.update(provider=provider, model=WEB.selector)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember ochre.', 'Noted ochre.'), ('Which color?', 'Ochre.')):
            for route in (WEB_NEARBY, WEB_BUILTIN):
                with post('Do not send to this provider override.', provider=route.name) as response:
                    assert response.status == 400, response.status
                fx.idle()
            if previous:
                # Same public model and the two other names still have the grant.
                # The selected mount can no longer serve the resolved base model.
                fx.grants[WEB.name] = [WEB.selector]
                fx.revision += 1
                with post('Do not send after revocation.') as response:
                    refused = finish(events(response), 'response.failed')
                assert not text_of(refused)
                fx.no_secrets(json.dumps(refused))
                fx.take(WEB, posted=False)
                fx.grants[WEB.name] = WEB.allowed
                fx.revision += 1
                history.append(('user', 'Do not send after revocation.'))
            fx.replies.append((WEB, resp(reply)))
            with post(prompt, provider=WEB.name if previous else None) as response:
                done = finish(events(response), 'response.completed')
                current, response_id = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert current and (not sid or sid == current) and response_id and previous != response_id
                assert text_of(done) == reply and done[-1]['response']['id'] == response_id
                assert done[-1]['response']['model'] == WEB.selector
                fx.no_secrets(json.dumps(done))
            body = fx.take(WEB, catalog=not previous)
            sid, previous = current, response_id
            history.append(('user', prompt))
            assert conversation(body['input']) == history and not body.get('tools')
            history.append(('assistant', reply))

        fx.replies.append((WEB, tool_events('read_file', {'path': fx.read_path.name}, 'call_ungranted')))
        with post('Do not run an ungranted tool.', new=True) as response:
            denied = finish(events(response), 'response.failed')
        body = fx.take(WEB)
        assert not body.get('tools') and not read()
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in denied)
        assert fx.read_value not in json.dumps(body) + json.dumps(denied)


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    draft, reviewed = 'status: draft', 'status: reviewed'
    target.write_text(draft + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', CHAT.pin, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 32, 140)) as tty:
        tty.expect_idle(timeout=5)
        for index, (decision, prompt, reply) in enumerate((
            (b'n', 'Consider the proposed edit.', 'Edit declined.'),
            (b'y', 'Make the same edit now.', 'Approved edit applied.'),
        )):
            ident = f'call_workbench_{index}'
            args = dict(path=target.name, old_text=draft, new_text=reviewed)
            fx.replies.extend(((CHAT, call('edit_file', args, ident)), (CHAT, answer(reply))))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == draft + '\n'
            first = fx.take(CHAT, catalog=index == 0, pending=1)
            history.append(('user', prompt))
            assert tool_names(first) == {'edit_file', 'manage_workspace'} and conversation(first['messages']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(CHAT, discover=False)
            assert tool_names(follow) == {'edit_file', 'manage_workspace'} and conversation(follow['messages']) == history
            result = receipt(follow['messages'], ident, 'edit_file', args)
            if decision == b'y':
                assert result.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == reviewed + '\n'
            else:
                assert 'access denied' in result.lower() and target.read_text(encoding='utf-8') == draft + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def exec_journey(fx):
    prompt, command = 'Suggest a fixture marker command.', 'printf fixture > must-not-run'
    blocked = fx.run('exec', '-p', CHAT.pin, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr, blocked
    fx.idle()
    for tag in (TAG, ''):
        fx.tag = tag
        fx.configure()
        suggestion = {'suggestions': [{'command': command, 'explanation': 'Preview only.', 'likelihood': 9}]}
        fx.replies.append((CHAT, call('suggest_commands', suggestion, 'call_preview')))
        preview = fx.run('exec', '--print-only', '-n', '1', '-p', CHAT.pin, prompt)
        assert preview.returncode == 0 and preview.stdout == command + '\n', preview
        assert not (fx.workspace / 'must-not-run').exists()
        body = fx.take(CHAT)
        assert tool_names(body) == {'suggest_commands'}
        assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}
    fx.tag = TAG
    fx.configure()


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    argv = [fx.binary, 'edit', '--no-session', '-p', EDIT.pin, '-f', TARGET, REQUEST]

    def unchanged():
        assert target.read_text(encoding='utf-8') == BEFORE
        state = target.stat()
        assert (state.st_ino, state.st_mtime_ns, state.st_mode) == (before.st_ino, before.st_mtime_ns, before.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append((EDIT, resp(PROPOSAL)))
        with closing(EditPty(argv, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take(EDIT, catalog=decision == b'n')
            assert not body.get('tools') and 'tool_choice' not in body
            (role, raw), = conversation(body['input'])
            proposal = json.loads(raw)
            assert role == 'user' and (proposal['target'], proposal['request'], proposal['snapshot']) == (
                TARGET, REQUEST, BEFORE)
            tty.send(decision)
            code, output = tty.finish()
            assert code == expected, (code, expected)
            fx.no_secrets(output)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == before.st_mode


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Shared(Path(sys.argv[1])) as fixture:
        web_journey(fixture)
        chat_journey(fixture)
        exec_journey(fixture)
        edit_journey(fixture)
    print('PASS: named Web startup and turn policy, PTY approval and follow-up, preview exec, and explicit edit')
