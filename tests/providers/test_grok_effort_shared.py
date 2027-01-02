#!/usr/bin/env python3
"""Scoped Grok effort through shared callers on a copied CLI and local peers.

This exercises local routing and approval behavior, not a live Grok service.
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
from web_agent_fixture import Fixture
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire
from test_grok_shared import conversation


PROVIDER = 'grok'
NEARBY = 'nearby'
MODEL = 'grok-4.6'
HIGH, LOW = MODEL + '-high', MODEL + '-low'
ALLOWED = [MODEL, HIGH, LOW]
TOKEN = 'synthetic-shared-delegated'
DECOY = 'synthetic-shared-nearby'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/scoped/main'
CATALOG, RESPONSES = MOUNT + '/models', MOUNT + '/responses'
COMMAND = 'printf fixture > must-not-run'
CAP = 1147


class Shared(Fixture):
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.trace, self.replies = [], deque()
        self.granted, self.revision = ALLOWED, 1

    def _setup(self, root):
        super()._setup(root)
        isolated = root / 'standalone'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        copy2(self.source, self.binary)
        self.env.update(PATH=str(isolated), TERM='xterm-256color',
                        NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    model: {MODEL}
    allowed_models: {json.dumps(ALLOWED)}
  {NEARBY}:
    type: openai_compatible
    model: {HIGH}
    allowed_models: {json.dumps(ALLOWED)}
    base_url: {self.provider_url}/inactive
    api_key: {DECOY}
proxy:
  url: {self.provider_url}
  token: {TOKEN}
  providers: [{PROVIDER}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(Handler):
            def reject_method(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject_method

            def do_GET(self):
                headers = self.record(fx.trace)
                if headers.get('authorization') != ['Bearer ' + TOKEN]:
                    return self.deny()
                if self.path == DISCOVERY:
                    def provider(name, mount, allowed):
                        return {'id': name, 'family': 'inference',
                                'routes': [{'name': name, 'profile': name,
                                            'local_prefix': mount + '/', 'websocket': False}],
                                'config': {'allowed_models': allowed}}
                    return self.doc({'revision': fx.revision, 'providers': [
                        provider(NEARBY, '/scoped/nearby', ALLOWED),
                        provider(PROVIDER, MOUNT, fx.granted),
                    ]})
                if self.path == CATALOG:
                    return self.doc({'data': [{'id': MODEL, 'api_backend': 'responses',
                                               'max_completion_tokens': CAP,
                                               'reasoning_efforts': [{'value': 'high'}, {'value': 'low'}]}]})
                return self.deny()

            def do_POST(self):
                try:
                    n = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(n)) if 0 < n <= 1_048_576 else None
                except (OSError, ValueError):
                    body = None
                headers = self.record(fx.trace, body)
                if (self.path != RESPONSES or headers.get('authorization') != ['Bearer ' + TOKEN]
                        or not isinstance(body, dict) or body.get('model') != MODEL or not fx.replies):
                    # Never forward even if called as a proxy.
                    return self.deny()
                self.reply(200, wire(fx.replies.popleft()), 'text/event-stream')

        return Peer

    def no_secrets(self, data):
        if isinstance(data, bytes):
            data = data.decode(errors='replace')
        assert all(value not in data for value in (TOKEN, DECOY, self.token)), 'fixture bearer leaked'

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def drain(self):
        rows, self.trace = self.trace, []
        for method, _, headers, body in rows:
            assert headers.get('authorization') == ['Bearer ' + TOKEN]
            assert not ({'proxy-authorization', 'cookie', 'x-api-key'} & headers.keys())
            if method == 'GET':
                assert body is None
            else:
                self.no_secrets(json.dumps(body))
        return rows

    def take(self, effort, *, cold=False, fresh=True, pending=0):
        rows = self.drain()
        routes = [(method, path) for method, path, _, _ in rows]
        expected = [('POST', RESPONSES)]
        if fresh:
            expected.insert(0, ('GET', DISCOVERY))
            if cold or ('GET', CATALOG) in routes:
                expected.insert(1, ('GET', CATALOG))
        assert routes == expected and len(self.replies) == pending, (routes, expected)
        _, _, headers, body = rows[-1]
        assert body['model'] == MODEL and body['reasoning'] == {'effort': effort, 'summary': 'auto'}
        assert body['stream'] is True and body['store'] is False
        assert {'messages', 'previous_response_id'}.isdisjoint(body)
        assert headers['x-grok-model-override'] == [MODEL]
        session = body['prompt_cache_key']
        assert session and headers['x-grok-session-id'] == headers['x-grok-conv-id'] == [session]
        return body

    def idle(self):
        assert not self.trace and not self.replies, [(m, p) for m, p, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', f'{PROVIDER}:{HIGH}')) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, overrides=None, fresh=False):
            data, key = request_body('', prompt, previous='' if fresh else previous)
            if overrides is not None:
                data.update(provider=PROVIDER, model=HIGH)
                data.update(overrides)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if fresh else sid, request_id=key)

        for prompt, reply in (('Remember amber.', 'Noted amber.'), ('Which color?', 'Amber.')):
            for override in ({'model': LOW}, {'model': MODEL}, {'provider': NEARBY}):
                with post('Reject this different selector.', overrides=override) as response:
                    assert response.status == 400, response.status
                fx.idle()

            if previous:
                # The current route still grants the selector, but only a
                # different discovered route grants its resolved base model.
                fx.granted, fx.revision = [HIGH, LOW], fx.revision + 1
                try:
                    with post('Do not dispatch with the base grant removed.') as response:
                        result = finish(events(response), 'response.failed')
                        assert not text_of(result)
                    routes = [(method, path) for method, path, _, _ in fx.drain()]
                    assert routes in ([('GET', DISCOVERY)], [('GET', DISCOVERY), ('GET', CATALOG)]), routes
                    fx.idle()
                finally:
                    fx.granted, fx.revision = ALLOWED, fx.revision + 1
                history.append(('user', 'Do not dispatch with the base grant removed.'))

            fx.replies.append(resp(reply))
            with post(prompt, overrides={} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or new_sid == sid) and rid and previous != rid
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == HIGH
                fx.no_secrets(json.dumps(result))
            body = fx.take('high', cold=not previous)
            sid, previous = new_sid, rid
            history.append(('user', prompt))
            assert conversation(body) == history and not body.get('tools') and 'tool_choice' not in body
            history.append(('assistant', reply))

        # A fresh session must inherit neither history nor file authority.
        prompt = 'Do not run the unsolicited tool.'
        fx.replies.append(tool_events('read_file', {'path': fx.read_path.name}, 'call_web_denied'))
        with post(prompt, fresh=True) as response:
            result = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in result)
        body = fx.take('high')
        assert conversation(body) == [('user', prompt)] and not body.get('tools') and not opened()
        assert fx.read_value not in json.dumps(body) + json.dumps(result)


def chat_journey(fx):
    # Same approval policy for an effort selector as for an ordinary pinned
    # model: only the approved write appears on disk and in its paired output.
    target = fx.workspace / 'chat-note.txt'
    original, replacement = 'status: draft', 'status: updated'
    target.write_text(original + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', f'{PROVIDER}:{LOW}', '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    actions = ((b'n', 'Consider updating the marker.', 'No change made.'),
               (b'y', 'Update the marker now.', 'Approved change made.'))
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 32, 140)) as tty:
        tty.expect_idle(timeout=5)
        for i, (decision, prompt, reply) in enumerate(actions):
            ident = f'call_chat_{i}'
            arguments = dict(path=target.name, old_text=original, new_text=replacement)
            fx.replies.extend((tool_events('edit_file', arguments, ident), resp(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == original + '\n'
            body = fx.take('low', pending=1)
            history.append(('user', prompt))
            assert conversation(body) == history
            assert sorted(t['name'] for t in body['tools']) == ['edit_file', 'manage_workspace']
            assert all(t['type'] == 'function' for t in body['tools'])
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take('low', fresh=False)
            assert follow['prompt_cache_key'] == body['prompt_cache_key']
            assert conversation(follow) == history
            call, receipt = follow['input'][-2:]
            assert call['type'] == 'function_call' and receipt['type'] == 'function_call_output'
            assert call['call_id'] == receipt['call_id'] == ident
            assert call['name'] == 'edit_file' and json.loads(call['arguments']) == arguments
            if decision == b'y':
                assert receipt['output'].startswith(f'Edited {target.resolve()}:')
                assert target.read_text(encoding='utf-8') == replacement + '\n'
            else:
                assert 'access denied' in receipt['output'].lower()
                assert target.read_text(encoding='utf-8') == original + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)


def exec_journey(fx):
    prompt = 'Suggest a fixture marker command.'
    pin = f'{PROVIDER}:{LOW}'
    blocked = fx.run('exec', '-p', pin, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr, blocked
    fx.idle()
    fx.replies.append(tool_events('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'Preview only.', 'likelihood': 9}]}, 'call_suggest'))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', pin, prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    body = fx.take('low')
    assert not (fx.workspace / 'must-not-run').exists()
    tool, = body['tools']
    assert tool['type'] == 'function' and tool['name'] == 'suggest_commands'
    assert body['tool_choice'] == {'type': 'function', 'name': 'suggest_commands'}
    assert prompt in conversation(body)[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    argv = [fx.binary, 'edit', '--no-session', '-p', f'{PROVIDER}:{HIGH}', '-f', TARGET, REQUEST]

    def unchanged():
        assert target.read_text(encoding='utf-8') == BEFORE
        current = target.stat()
        assert (current.st_ino, current.st_mtime_ns, current.st_mode) == (
            before.st_ino, before.st_mtime_ns, before.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append(resp(PROPOSAL))
        with closing(EditPty(argv, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take('high')
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body)
            request = json.loads(content)
            assert role == 'user' and (request['target'], request['request'], request['snapshot']) == (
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
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Shared(Path(sys.argv[1])) as fixture:
        web_journey(fixture)
        chat_journey(fixture)
        exec_journey(fixture)
        edit_journey(fixture)
    print('PASS: scoped effort keeps Web turns pinned, PTY tool approval, print-only exec, and explicit edits')
