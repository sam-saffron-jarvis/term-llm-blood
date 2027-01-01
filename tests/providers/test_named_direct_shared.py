#!/usr/bin/env python3
"""Named direct profiles through shared callers, on a copied CLI and local peers.

The fixture does not forward traffic. This exercises protocol and local policy,
not either live provider service.
"""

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
from opencode_fixture import answer, call
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, wire


SIBLING = 'nearby-studio'
OTHER_MODEL = 'permitted-alternate'
DENIED_MODEL = 'outside-admission'
HEADER = 'fixture-selected-profile'
COMMAND = 'printf fixture > must-not-run'


class Direct(Fixture):
    def __init__(self, source, name, family, model):
        super().__init__()
        self.source = source
        self.name, self.family, self.model = name, family, model
        self.pin = f'{name}:{model}'
        self.mount = f'/local/{name}/v1'
        self.endpoint = self.mount + '/chat/completions'
        self.key = f'synthetic-{name}-direct'
        self.canonical = family
        self.pending = deque()
        self.trace = []

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(self.source, self.binary)
        assert list(standalone.iterdir()) == [self.binary] and not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        # Different endpoints, tokens and headers make sibling and canonical
        # routing mistakes observable, even though all profiles can use MODEL.
        self.config.write_text(f'''default_provider: {self.name}
provider_discovery: config
providers:
  {self.name}:
    type: {self.family}
    model: {self.model}
    allowed_models: [{self.model}, {OTHER_MODEL}]
    base_url: {self.provider_url}{self.mount}
    api_key: {self.key}
    headers:
      X-Fixture-Profile: {HEADER}
  {SIBLING}:
    type: {self.family}
    model: {self.model}
    allowed_models: [{self.model}]
    base_url: {self.provider_url}/nearby
    api_key: synthetic-nearby-token
    headers:
      X-Fixture-Profile: fixture-nearby
  {self.canonical}:
    type: {self.canonical}
    model: {self.model}
    allowed_models: [{self.model}]
    base_url: {self.provider_url}/canonical
    api_key: synthetic-canonical-token
    headers:
      X-Fixture-Profile: fixture-canonical
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(Handler):
            def reject(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject

            def do_GET(self):
                headers = self.record(fx.trace)
                if (fx.family != 'opencode-go' or self.path != fx.mount + '/models'
                        or headers.get('authorization') != ['Bearer ' + fx.key]
                        or headers.get('x-fixture-profile') != [HEADER]):
                    return self.deny()
                self.doc({'data': [{'id': fx.model}]})

            def do_POST(self):
                try:
                    n = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(n)) if 0 < n <= 1_048_576 else None
                except (OSError, ValueError):
                    body = None
                headers = self.record(fx.trace, body)
                if (self.path != fx.endpoint or not isinstance(body, dict) or not fx.pending
                        or headers.get('authorization') != ['Bearer ' + fx.key]
                        or headers.get('x-fixture-profile') != [HEADER]):
                    return self.deny()
                rows = fx.pending.popleft()
                self.reply(200, wire(rows, responses=False), 'text/event-stream')

        return Peer

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        assert self.key not in result.stdout + result.stderr
        return result

    def take(self, *, pending=0, launch=True):
        routes = [(verb, uri) for verb, uri, _, _ in self.trace]
        expected = [('POST', self.endpoint)]
        if launch and self.family == 'opencode-go':
            expected.insert(0, ('GET', self.mount + '/models'))
        assert routes == expected and len(self.pending) == pending, routes
        _, _, headers, body = self.trace.pop()
        self.trace.clear()
        assert headers['authorization'] == ['Bearer ' + self.key]
        assert headers['x-fixture-profile'] == [HEADER]
        assert body['model'] == self.model and body['stream'] is True and 'input' not in body
        assert 'messages' in body
        assert all(secret not in json.dumps(body) for secret in (self.key, self.token,
                   'synthetic-nearby-token', 'synthetic-canonical-token'))
        return body

    def assert_idle(self):
        assert not self.trace and not self.pending, [(verb, uri) for verb, uri, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.assert_idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def conversation(body):
    return [(m['role'], text_content(m)) for m in body['messages']
            if m['role'] in ('user', 'assistant') and text_content(m)]


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', fx.pin)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        for prompt, reply in (('Remember pale green.', 'Noted pale green.'),
                              ('Which shade?', 'Pale green.')):
            for override in ({'provider': SIBLING}, {'provider': fx.canonical}, {'model': OTHER_MODEL}):
                data, key = request_body('', 'Reject a different launch identity.', previous=previous)
                data.update(provider=fx.name, model=fx.model)
                data.update(override)
                with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
                    assert response.status == 400, response.status
                fx.assert_idle()

            data, key = request_body('', prompt, previous=previous)
            if previous:
                data.update(provider=fx.name, model=fx.model)
            fx.pending.append(answer(reply))
            with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or sid == next_sid) and rid and rid != previous
                assert text_of(result) == reply
                assert result[-1]['response']['id'] == rid and result[-1]['response']['model'] == fx.model
                sid, previous = next_sid, rid
            body = fx.take()
            history.append(('user', prompt))
            assert conversation(body) == history
            assert not tool_names(body) and 'tool_choice' not in body
            history.append(('assistant', reply))

        # A model cannot escalate the tool-free launch, even after a successful continuation.
        fx.pending.append(call('read_file', {'path': fx.read_path.name}, 'call_unadvertised'))
        data, key = request_body('', 'No file access was granted.', previous=previous)
        with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
            failed = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in failed)
        body = fx.take()
        assert not tool_names(body) and 'tool_choice' not in body and not opened()
        assert fx.read_value not in json.dumps(body) + json.dumps(failed)


def exec_journey(fx):
    prompt = 'Suggest a fixture marker command.'
    for args, reason in (([], 'non-interactive'),
                         (['--print-only', '-p', f'{fx.name}:{DENIED_MODEL}'], 'allowed_models')):
        denied = fx.run('exec', *args, prompt)
        assert denied.returncode != 0 and not denied.stdout and reason in denied.stderr, denied
        fx.assert_idle()

    fx.pending.append(call('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'Print the proposal only.', 'likelihood': 9}]}, 'call_suggestion'))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', fx.pin, prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    assert not (fx.workspace / 'must-not-run').exists()
    body = fx.take()
    assert tool_names(body) == {'suggest_commands'}
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}
    assert prompt in conversation(body)[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    old = target.stat()
    args = [fx.binary, 'edit', '--no-session', '-p', fx.pin, '-f', TARGET, REQUEST]

    def unchanged():
        current = target.stat()
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (current.st_ino, current.st_mtime_ns, current.st_mode) == (old.st_ino, old.st_mtime_ns, old.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.pending.append(answer(PROPOSAL))
        with closing(EditPty(args, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take()
            assert not tool_names(body) and 'tool_choice' not in body
            (role, content), = conversation(body)
            assert role == 'user' and json.loads(content)['snapshot'] == BEFORE
            tty.send(decision)
            code, raw = tty.finish()
            assert code == expected and fx.key.encode() not in raw
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == old.st_mode


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    draft, approved, denied = 'name: draft\n', 'name: approved\n', 'name: decline\n'
    target.write_text(draft, encoding='utf-8')
    plan = (
        ('Change the marker after approval.', 'First marker applied.', draft, approved, b'y'),
        ('Consider a second marker change.', 'Second marker declined.', approved, denied, b'n'),
    )
    args = [str(fx.binary), 'chat', '-p', fx.pin, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), args, fx.env, fx.workspace, 34, 160)) as tty:
        tty.expect_idle(timeout=5)
        for index, (prompt, reply, original, replacement, decision) in enumerate(plan):
            ident = f'call_edit_{index}'
            action = dict(path=target.name, old_text=original.strip(), new_text=replacement.strip())
            fx.pending.extend((call('edit_file', action, ident), answer(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == original
            history.append(('user', prompt))
            body = fx.take(pending=1, launch=index == 0)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            body = fx.take(launch=False)
            output = receipt(body['messages'], ident, 'edit_file', action)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body) == history
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == replacement
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == original
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
    fx.assert_idle()


def check(binary):
    for name, family, model in (('research-studio', 'zen', 'deepseek-v4-flash'),
                                ('night-shift', 'opencode-go', 'future-fixture-44')):
        with Direct(binary, name, family, model) as fx:
            web_journey(fx)
            exec_journey(fx)
            edit_journey(fx)
            chat_journey(fx)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: named direct profiles preserve Web session pins, print-only exec and explicit edit approvals')
