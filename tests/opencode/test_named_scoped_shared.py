#!/usr/bin/env python3
"""Exercise named delegated Go profiles in shared callers, entirely on loopback."""

from collections import deque
from contextlib import closing
import json
from pathlib import Path
from shutil import copy2
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content, tool_names
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import answer, call, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire


CANONICAL = 'opencode-go'
WEB, CHAT = 'review-lab', 'command-lab'
WEB_BASE, CHAT_MODEL = 'quarry-responses-63', 'future-fixture-44'
WEB_MODEL = WEB_BASE + '-high'
DISCOVERY = '/_proxy/client/v2/providers'
PUBLIC = '/metadata/api.json'
MOUNTS = {WEB: '/local/review/v1', CHAT: '/local/commands/v1', CANONICAL: '/unused/canonical'}
ENDPOINTS = {WEB: MOUNTS[WEB] + '/responses', CHAT: MOUNTS[CHAT] + '/chat/completions'}
ALLOWED = {WEB: [WEB_BASE, WEB_MODEL], CHAT: [CHAT_MODEL], CANONICAL: [WEB_BASE, WEB_MODEL, CHAT_MODEL]}
TOKEN = 'synthetic-only-proxy-bearer'
COMMAND = 'printf fixture > must-not-run'


class Shared(Fixture):
    def __init__(self, binary):
        super().__init__()
        self.source = binary
        self.trace, self.pending = [], deque()
        self.grants = {**ALLOWED, CHAT: [CHAT_MODEL, WEB_BASE, WEB_MODEL]}
        self.revision = 1

    def _setup(self, root):
        super()._setup(root)
        isolated = root / 'standalone'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(isolated), TERM='xterm-256color', NO_PROXY='127.0.0.1',
                        no_proxy='127.0.0.1', OPENCODE_CATALOG_BASE_URL=self.provider_url + '/metadata')
        providers = ''.join(f'''  {key}:
    type: {CANONICAL}
    model: {model}
    allowed_models: {json.dumps(ALLOWED[key])}
    base_url: {self.provider_url}/inactive/{key}
    api_key: synthetic-direct-{key}
    headers:
      X-Fixture-Direct: synthetic-header-{key}
''' for key, model in ((WEB, WEB_BASE), (CHAT, CHAT_MODEL), (CANONICAL, WEB_BASE)))
        self.config.write_text(f'''default_provider: {WEB}
provider_discovery: config
providers:
{providers}proxy:
  url: {self.provider_url}
  token: {TOKEN}
  providers: [{WEB}, {CHAT}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def discovery(self):
        # Put the decoys ahead of the Web alias. Neither a common profile nor
        # another entry granting the selected model makes that entry eligible.
        return {'revision': self.revision, 'providers': [
            {'id': key, 'family': 'inference', 'config': {'type': CANONICAL, 'allowed_models': self.grants[key]},
             'routes': [{'name': key, 'profile': CANONICAL, 'local_prefix': MOUNTS[key] + '/',
                         'websocket': False}]}
            for key in (CHAT, CANONICAL, WEB)]}

    def _handler(self):
        fx = self

        class Peer(Handler):
            def reject_method(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject_method

            def do_GET(self):
                headers = self.record(fx.trace)
                if self.path == PUBLIC:
                    if {'authorization', 'proxy-authorization', 'x-api-key', 'x-goog-api-key', 'x-opencode-client',
                        'x-opencode-session', 'session_id', 'cookie', 'x-fixture-direct'} & headers.keys():
                        return self.deny()
                    return self.doc({CANONICAL: {'npm': '@ai-sdk/openai-compatible', 'models': {
                        WEB_BASE: {'id': WEB_BASE, 'provider': {'npm': '@ai-sdk/openai'},
                                   'reasoning_options': [{'type': 'effort', 'values': ['high']}]},
                        CHAT_MODEL: {'id': CHAT_MODEL},
                    }}, WEB: {'npm': '@ai-sdk/openai-compatible', 'models': {WEB_BASE: {'id': WEB_BASE}}}})
                if headers.get('authorization') != ['Bearer ' + TOKEN] or 'x-fixture-direct' in headers:
                    return self.deny()
                if self.path == DISCOVERY:
                    return self.doc(fx.discovery())
                ids = {WEB: [WEB_BASE], CHAT: [CHAT_MODEL], CANONICAL: [CHAT_MODEL, WEB_BASE]}
                for key, mount in MOUNTS.items():
                    if self.path == mount + '/models':
                        return self.doc({'data': [{'id': model} for model in ids[key]]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                headers = self.record(fx.trace, body)
                if (not isinstance(body, dict) or headers.get('authorization') != ['Bearer ' + TOKEN]
                        or 'x-fixture-direct' in headers or not fx.pending or self.path != fx.pending[0][0]):
                    # Includes any absolute-form request trying the HTTP proxy.
                    return self.deny()
                _, payload = fx.pending.popleft()
                self.reply(200, payload, 'text/event-stream')

        return Peer

    def queue(self, key, rows):
        self.pending.append((ENDPOINTS[key], wire(rows, responses=key == WEB)))

    def no_secrets(self, value):
        if not isinstance(value, bytes):
            value = value.encode()
        assert all(secret.encode() not in value for secret in
                   (TOKEN, self.token, 'synthetic-direct-', 'synthetic-header-'))

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def take(self, key, *, fresh=True, pending=0):
        actual = [(method, path) for method, path, _, _ in self.trace]
        resolution = [('GET', DISCOVERY), ('GET', MOUNTS[key] + '/models'), ('GET', PUBLIC)] if fresh else []
        assert actual == resolution + [('POST', ENDPOINTS[key])], actual
        assert len(self.pending) == pending, 'unconsumed provider replies'
        for method, path, headers, body in self.trace:
            if path != PUBLIC:
                assert headers.get('authorization') == ['Bearer ' + TOKEN] and 'x-fixture-direct' not in headers
            if method == 'GET':
                assert body is None
        _, _, headers, body = self.trace[-1]
        self.trace.clear()
        self.no_secrets(json.dumps(body))
        assert body['stream'] is True
        if key == WEB:
            assert body['model'] == WEB_BASE and body['reasoning']['effort'] == 'high'
            assert body.get('store') is not True and {'messages', 'previous_response_id'}.isdisjoint(body)
            assert headers['session_id'] == headers['x-opencode-session'] and headers['session_id'][0]
        else:
            assert body['model'] == CHAT_MODEL and 'input' not in body
        return body

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]

    def idle(self):
        assert not self.trace and not self.pending, [(method, path) for method, path, _, _ in self.trace]


def pin(key):
    return f'{key}:{WEB_MODEL if key == WEB else CHAT_MODEL}'


def conversation(items):
    return [(m['role'], text_content(m)) for m in items
            if m.get('role') in ('user', 'assistant') and text_content(m)]


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', pin(WEB))) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, overrides=None):
            data, key = request_body('', prompt, previous=previous)
            if overrides is not None:
                data.update(provider=WEB, model=WEB_MODEL)
                data.update(overrides)
            return http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key)

        for prompt, reply in (('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')):
            for override in ({'provider': CHAT}, {'provider': CANONICAL}, {'model': WEB_BASE}):
                with post('Do not dispatch this override.', overrides=override) as response:
                    assert response.status == 400, response.status
                fx.idle()

            fx.queue(WEB, resp(reply))
            with post(prompt, overrides={} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or new_sid == sid) and rid and rid != previous
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                fx.no_secrets(json.dumps(result))
                sid, previous = new_sid, rid
            body = fx.take(WEB)
            history.append(('user', prompt))
            assert conversation(body['input']) == history
            assert not body.get('tools') and 'tool_choice' not in body
            history.append(('assistant', reply))

        # A synthetically streamed tool request does not create authority.
        fx.queue(WEB, tool_events('read_file', {'path': fx.read_path.name}, 'call_web_denied'))
        data, key = request_body('', 'Do not run the unsolicited tool.')
        with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
            result = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in result)
        body = fx.take(WEB)
        assert not body.get('tools') and not opened()
        assert fx.read_value not in json.dumps(body) + json.dumps(result)

        # A later turn must not borrow discovery permission from a nearby
        # profile advertising both the selected spelling and the wire ID.
        fx.grants[WEB] = [CHAT_MODEL]
        fx.revision += 1
        try:
            with post('Do not dispatch this revoked turn.') as response:
                finish(events(response), 'response.failed')
            actual = [(method, path) for method, path, _, _ in fx.trace]
            assert actual == [('GET', DISCOVERY)], actual
            fx.trace.clear()
        finally:
            fx.grants[WEB] = ALLOWED[WEB]
            fx.revision += 1


def exec_journey(fx):
    prompt = 'Suggest a fixture marker command.'
    result = fx.run('exec', '-p', pin(CHAT), prompt)
    assert result.returncode != 0 and not result.stdout and 'non-interactive' in result.stderr
    fx.idle()
    result = fx.run('exec', '--print-only', '-p', f'{CHAT}:{WEB_MODEL}', prompt)
    assert result.returncode != 0 and not result.stdout and 'allowed_models' in result.stderr
    fx.idle()

    fx.queue(CHAT, call('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'Only preview the command.', 'likelihood': 9}]}))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', pin(CHAT), prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    assert not (fx.workspace / 'must-not-run').exists()
    body = fx.take(CHAT)
    assert tool_names(body) == {'suggest_commands'}
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}
    assert prompt in conversation(body['messages'])[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    old = target.stat()
    args = [fx.binary, 'edit', '--no-session', '-p', pin(WEB), '-f', TARGET, REQUEST]

    def unchanged():
        current = target.stat()
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (current.st_ino, current.st_mtime_ns, current.st_mode) == (old.st_ino, old.st_mtime_ns, old.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.queue(WEB, resp(PROPOSAL))
        with closing(EditPty(args, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take(WEB)
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body['input'])
            request = json.loads(content)
            assert role == 'user' and (request['target'], request['request'], request['snapshot']) == (TARGET, REQUEST, BEFORE)
            tty.send(decision)
            code, raw = tty.finish()
            assert code == expected, (code, expected)
            fx.no_secrets(raw)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == old.st_mode


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    draft, approved, declined = 'status: draft\n', 'status: approved\n', 'status: declined\n'
    target.write_text(draft, encoding='utf-8')
    plans = (('Update the note.', 'Approved update.', draft, approved, b'y'),
             ('Consider another edit.', 'Declined update.', approved, declined, b'n'))
    args = [str(fx.binary), 'chat', '-p', pin(CHAT), '--no-session', '--no-search', '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), args, fx.env, fx.workspace, 34, 160)) as tty:
        tty.expect_idle(timeout=5)
        for index, (prompt, reply, original, replacement, decision) in enumerate(plans):
            ident = f'call_edit_{index}'
            action = dict(path=target.name, old_text=original.strip(), new_text=replacement.strip())
            fx.queue(CHAT, call('edit_file', action, ident))
            fx.queue(CHAT, answer(reply))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == original
            history.append(('user', prompt))
            body = fx.take(CHAT, pending=1)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            body = fx.take(CHAT, fresh=False)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            output = receipt(body['messages'], ident, 'edit_file', action)
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == replacement
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == original
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)


def check(binary):
    with Shared(binary) as fx:
        web_journey(fx)
        exec_journey(fx)
        edit_journey(fx)
        chat_journey(fx)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: named delegated profiles preserve per-turn Web and PTY policy, print-only exec and explicit edit approvals')
