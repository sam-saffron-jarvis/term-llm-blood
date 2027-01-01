#!/usr/bin/env python3
"""Named OpenAI Responses across repeated shared turns and explicit local approval."""

from collections import deque
from contextlib import closing
import json
import os
from pathlib import Path
from secrets import token_hex
from shutil import copy2
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire
from test_tagged_shared import conversation


ALIAS, NEARBY, CANONICAL = 'review-bench', 'review-next', 'openai'
MODEL, OTHER = 'gpt-4.1', 'gpt-4.1-mini'
PIN = f'{ALIAS}:{MODEL}'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/scoped/review/v1'
RESPONSES = MOUNT + '/responses'
MODELS = MOUNT + '/models'
PRIVATE = {'proxy-authorization', 'cookie', 'x-api-key', 'x-fixture-direct'}


class Shared(Fixture):
    def __init__(self, source, tag=''):
        super().__init__()
        self.source, self.tag = source, tag
        self.caller = 'sk-tlp-' + token_hex(32)
        self.direct = 'synthetic-direct-' + token_hex(12)
        self.granted, self.revision = [MODEL], 1
        self.trace, self.replies = [], deque()

    @property
    def bearer(self):
        return 'Bearer ' + self.caller + ('.' + self.tag if self.tag else '')

    def _setup(self, root):
        super()._setup(root)  # Short private /tmp root and a non-forwarding loopback sink.
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        entries = ''.join(f'''  {name}:
    type: openai
    model: {MODEL if name == ALIAS else OTHER}
    allowed_models: {json.dumps([MODEL] if name == ALIAS else [MODEL, OTHER])}
    base_url: {self.provider_url}/direct/{name}
    api_key: {self.direct}-{name}
    headers:
      X-Fixture-Direct: {self.direct}-{name}
''' for name in (CANONICAL, NEARBY, ALIAS))
        tag = f'  tag: {self.tag}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {ALIAS}
provider_discovery: config
providers:
{entries}proxy:
  url: {self.provider_url}
  token: {self.caller}
{tag}  providers: [{ALIAS}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(Handler):
            def authorized(self, body=None):
                headers = self.record(fx.trace, body)
                return headers.get('authorization') == [fx.bearer] and not PRIVATE & headers.keys()

            def unexpected(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = unexpected

            def do_GET(self):
                if not self.authorized():
                    return self.deny()
                if self.path == DISCOVERY:
                    def entry(name, mount, grants):
                        return {'id': name, 'family': 'inference',
                                'config': {'type': 'openai', 'allowed_models': grants},
                                'routes': [{'name': 'route-' + name, 'profile': 'openai',
                                            'local_prefix': mount + '/', 'websocket': False}]}
                    return self.doc({'revision': fx.revision, 'providers': [
                        entry(CANONICAL, '/decoy/canonical/v1', [MODEL, OTHER]),
                        entry(NEARBY, '/decoy/nearby/v1', [MODEL, OTHER]),
                        entry(ALIAS, MOUNT, fx.granted),
                    ]})
                if self.path == MODELS:
                    return self.doc({'data': [{'id': MODEL}, {'id': OTHER}]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if (not self.authorized(body) or self.path != RESPONSES or not fx.replies
                        or not isinstance(body, dict) or body.get('model') != MODEL):
                    return self.deny()
                self.reply(200, wire(fx.replies.popleft()), 'text/event-stream')

        return Peer

    def no_secrets(self, text):
        if isinstance(text, bytes):
            text = text.decode(errors='replace')
        assert not any(secret in text for secret in (self.caller, self.direct, self.token)), (
            'fixture authority leaked')

    def take(self, *, fresh=True, dispatch=True, pending=0):
        rows, self.trace = self.trace, []
        paths = [(method, path) for method, path, _, _ in rows]
        expected = [('GET', DISCOVERY)] if fresh else []
        if fresh and dispatch and ('GET', MODELS) in paths:
            expected.append(('GET', MODELS))
        if dispatch:
            expected.append(('POST', RESPONSES))
        assert paths == expected and len(self.replies) == pending, (paths, expected, len(self.replies))
        for method, _, headers, body in rows:
            assert headers.get('authorization') == [self.bearer] and not PRIVATE & headers.keys()
            assert method != 'GET' or body is None
            self.no_secrets(json.dumps(body))
        if dispatch:
            body = rows[-1][-1]
            assert body['model'] == MODEL and body['stream'] is True and body['store'] is False
            assert isinstance(body['input'], list) and {'messages', 'previous_response_id'}.isdisjoint(body)
            return body

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def idle(self):
        assert not self.trace and not self.replies, [(m, p) for m, p, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def tools(body):
    return {item['name'] for item in (body.get('tools') or [])}


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', PIN)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, overrides=None, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            if overrides is not None:
                data.update(provider=ALIAS, model=MODEL)
                data.update(overrides)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')):
            for overrides in ({'provider': NEARBY}, {'provider': CANONICAL}, {'model': OTHER}):
                with post('Do not rebind this listener.', overrides=overrides) as response:
                    assert response.status == 400, response.status
                fx.idle()
            if previous:
                # Other discovered routes and the scoped catalog still offer MODEL;
                # neither may substitute for the selected alias's current grant.
                fx.granted, fx.revision = [OTHER], fx.revision + 1
                with post('Do not dispatch this revoked turn.') as response:
                    result = finish(events(response), 'response.failed')
                assert not text_of(result)
                fx.no_secrets(json.dumps(result))
                fx.take(dispatch=False)
                fx.granted, fx.revision = [MODEL], fx.revision + 1

            fx.replies.append(resp(reply))
            with post(prompt, overrides={} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or next_sid == sid) and rid and rid != previous
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == MODEL
                fx.no_secrets(json.dumps(result))
                sid, previous = next_sid, rid
            body = fx.take()
            history.append(('user', prompt))
            assert conversation(body['input']) == history and not tools(body)
            history.append(('assistant', reply))

        fx.replies.append(tool_events('read_file', {'path': fx.read_path.name}, 'call_ungranted'))
        prompt = 'This new session cannot grant unconfigured tools.'
        with post(prompt, new=True) as response:
            failed = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in failed)
        body = fx.take()
        assert conversation(body['input']) == [('user', prompt)] and not tools(body)
        assert not opened() and fx.read_value not in json.dumps(body) + json.dumps(failed)
        fx.no_secrets(json.dumps(failed))
    fx.no_secrets(server.log.read_bytes())


def chat_journey(fx):
    target = fx.workspace / 'pty-note.txt'
    old, new = 'status: draft', 'status: verified'
    target.write_text(old + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', PIN, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 34, 150)) as tty:
        tty.expect_idle(timeout=5)
        tty.send(f'/model {ALIAS}:{OTHER}\r'.encode())
        tty.expect('allowed_models', timeout=5)
        tty.send(b'/model\r')
        tty.expect(f'Current model: {PIN}', timeout=5)
        fx.idle()
        for decision, prompt, reply in ((b'n', 'Propose the note change.', 'The note is unchanged.'),
                                       (b'y', 'Apply the same change.', 'The note is updated.')):
            ident = f'call_edit_{len(history)}'
            args = dict(path=target.name, old_text=old, new_text=new)
            fx.replies.extend((tool_events('edit_file', args, ident), resp(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == old + '\n'
            first = fx.take(pending=1)
            history.append(('user', prompt))
            assert tools(first) == {'edit_file', 'manage_workspace'} and conversation(first['input']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(fresh=False)
            assert tools(follow) == {'edit_file', 'manage_workspace'} and conversation(follow['input']) == history
            call, receipt = follow['input'][-2:]
            assert (call['type'], call['name'], call['call_id']) == ('function_call', 'edit_file', ident)
            assert json.loads(call['arguments']) == args
            assert (receipt['type'], receipt['call_id']) == ('function_call_output', ident)
            expected, line = (f'Edited {target.resolve()}:', new) if decision == b'y' else ('access denied', old)
            assert expected.lower() in receipt['output'].lower()
            assert target.read_text(encoding='utf-8') == line + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def exec_journey(fx):
    prompt, marker = 'Suggest a fixture marker command.', 'must-not-run'
    command = f'printf fixture > {marker}'
    blocked = fx.run('exec', '-p', PIN, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr
    fx.idle()
    fx.replies.append(tool_events('suggest_commands', {'suggestions': [
        {'command': command, 'explanation': 'Preview only.', 'likelihood': 9}]}, 'call_suggest'))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', PIN, prompt)
    assert result.returncode == 0 and result.stdout == command + '\n', result
    assert not (fx.workspace / marker).exists()
    body = fx.take()
    assert tools(body) == {'suggest_commands'}
    assert body['tool_choice'] == {'type': 'function', 'name': 'suggest_commands'}
    assert prompt in conversation(body['input'])[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    argv = [fx.binary, 'edit', '--no-session', '-p', PIN, '-f', TARGET, REQUEST]

    def unchanged():
        current = target.stat()
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (current.st_ino, current.st_mtime_ns, current.st_mode) == (
            before.st_ino, before.st_mtime_ns, before.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append(resp(PROPOSAL))
        with closing(EditPty(argv, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take()
            assert not tools(body) and 'tool_choice' not in body
            (role, payload), = conversation(body['input'])
            proposal = json.loads(payload)
            assert role == 'user' and (proposal['target'], proposal['request'], proposal['snapshot']) == (
                TARGET, REQUEST, BEFORE)
            tty.send(decision)
            code, raw = tty.finish()
            assert code == expected, (code, expected)
            fx.no_secrets(raw)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == before.st_mode


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    with Shared(source) as fixture:
        web_journey(fixture)
    with Shared(source, 'Shared.Pty-1') as fixture:
        web_journey(fixture)
        chat_journey(fixture)
        exec_journey(fixture)
        edit_journey(fixture)
    print('PASS: tagged and untagged named Responses preserve shared-session policy and approval (loopback only)')
