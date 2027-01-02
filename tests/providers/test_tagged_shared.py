#!/usr/bin/env python3
"""Tagged canonical proxy streams through Web, PTY, exec and edit, offline only."""

from collections import deque
from contextlib import closing
import json
from pathlib import Path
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


TOKEN = 'sk-tlp-' + '3241abcdef987650' * 4
DECOY = 'synthetic-nearby-direct-key'
NEARBY = 'nearby'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/scoped/shared'
CATALOG = MOUNT + '/models'
GROK_MODEL = 'grok-4.6'
CHAT_MODEL, RESP_MODEL = 'gpt-4.1', 'gpt-5.4'


class Scoped(Fixture):
    def __init__(self, source, provider, model, suffix, *, effort=''):
        super().__init__()
        self.source, self.provider, self.model, self.suffix = source, provider, model, suffix
        self.effort = effort
        self.selector = f'{model}-{effort}' if effort else model
        self.allowed = list(dict.fromkeys((model, self.selector)))
        self.granted = self.allowed[:]
        self.endpoint = MOUNT + suffix
        self.tag = f'{provider}.shared_{"chat" if suffix.startswith("/chat") else "r"}-1'
        self.pin = f'{provider}:{self.selector}'
        self.revision = 1
        self.trace, self.replies = [], deque()

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        self.configure()

    def configure(self):
        tag = f'  tag: {self.tag}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {self.provider}
provider_discovery: config
providers:
  {self.provider}:
    type: {self.provider}
    model: {self.model}
    allowed_models: {json.dumps(self.allowed)}
  {NEARBY}:
    type: openai_compatible
    model: {self.selector}
    allowed_models: {json.dumps(self.allowed)}
    base_url: {self.provider_url}/inactive
    api_key: {DECOY}
proxy:
  url: {self.provider_url}
  token: {TOKEN}
{tag}  providers: [{self.provider}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    @property
    def bearer(self):
        return 'Bearer ' + TOKEN + ('.' + self.tag if self.tag else '')

    def _handler(self):
        fx = self

        class Peer(Handler):
            def authorized(self, body=None):
                headers = self.record(fx.trace, body)
                return (headers.get('authorization') == [fx.bearer]
                        and not {'proxy-authorization', 'x-api-key', 'cookie'} & headers.keys())

            def unexpected(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = unexpected

            def do_GET(self):
                if not self.authorized():
                    return self.deny()
                if self.path == DISCOVERY:
                    def provider(name, mount, grants):
                        return {'id': name, 'family': 'inference', 'config': {'allowed_models': grants},
                                'routes': [{'name': name, 'profile': fx.provider,
                                            'local_prefix': mount + '/', 'websocket': False}]}
                    return self.doc({'revision': fx.revision, 'providers': [
                        provider(NEARBY, '/scoped/inactive', fx.allowed),
                        provider(fx.provider, MOUNT, fx.granted),
                    ]})
                if self.path == CATALOG:
                    return self.doc({'data': [{'id': fx.model, 'api_backend': 'responses',
                                               'reasoning_efforts': [{'value': fx.effort or 'high'}],
                                               'vendor': 'OpenAI', 'model_picker_enabled': True,
                                               'capabilities': {'type': 'chat'},
                                               'supported_endpoints': [fx.suffix]}]})
                return self.deny()

            def do_POST(self):
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(length)) if 0 < length <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if (not self.authorized(body) or self.path != fx.endpoint
                        or not isinstance(body, dict) or body.get('model') != fx.model
                        or not body.get('stream') or not fx.replies):
                    # Includes absolute-form proxy requests and any attempted fallback.
                    return self.deny()
                self.reply(200, wire(fx.replies.popleft(), responses=fx.suffix == '/responses'),
                           'text/event-stream')

        return Peer

    def no_secrets(self, value):
        if isinstance(value, bytes):
            value = value.decode(errors='replace')
        assert all(key not in value for key in (TOKEN, DECOY, self.token)), 'fixture bearer leaked'

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def idle(self):
        assert not self.trace and not self.replies, [(m, p) for m, p, _, _ in self.trace]

    def take(self, *, fresh=True, cold=False, dispatched=True, pending=0):
        rows, self.trace = self.trace, []
        actual = [(method, path) for method, path, _, _ in rows]
        expected = [('GET', DISCOVERY)] if fresh else []
        if cold or ('GET', CATALOG) in actual:
            assert fresh, 'an in-turn continuation resolved its binding again'
            expected.append(('GET', CATALOG))
        if dispatched:
            expected.append(('POST', self.endpoint))
        assert actual == expected and len(self.replies) == pending, (actual, expected)
        for _, _, headers, body in rows:
            assert headers.get('authorization') == [self.bearer], 'missing or duplicated caller bearer'
            assert not {'proxy-authorization', 'x-api-key', 'cookie'} & headers.keys()
            self.no_secrets(json.dumps(body))
        if not dispatched:
            return None
        body = rows[-1][3]
        assert body['model'] == self.model and body['stream'] is True
        if self.effort:
            assert body['reasoning'] == {'effort': self.effort, 'summary': 'auto'}
            assert body['store'] is False and body['prompt_cache_key']
        return body

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def conversation(items):
    out = []
    for item in items:
        value = item.get('content')
        if item.get('role') in ('user', 'assistant') and value:
            out.append((item['role'], value if isinstance(value, str) else
                        ''.join(part['text'] for part in value)))
    return out


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', fx.pin)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, overrides=None, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            if overrides is not None:
                data.update(provider=fx.provider, model=fx.selector)
                data.update(overrides)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember amber.', 'Noted amber.'), ('Which color?', 'Amber.')):
            for override in ({'provider': NEARBY}, {'model': fx.model}):
                with post('Do not route this override.', overrides=override) as refused:
                    assert refused.status == 400, refused.status
                fx.idle()
            if previous:
                # Same selector, current mount and session; only the nearby
                # binding still grants the resolved model, so it must not run.
                fx.granted, fx.revision = [fx.selector], fx.revision + 1
                with post('Do not send with the base grant revoked.') as response:
                    result = finish(events(response), 'response.failed')
                assert not text_of(result)
                fx.no_secrets(json.dumps(result))
                fx.take(dispatched=False)
                fx.granted, fx.revision = fx.allowed[:], fx.revision + 1
                history.append(('user', 'Do not send with the base grant revoked.'))

            fx.replies.append(resp(reply))
            with post(prompt, overrides={} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or sid == new_sid) and rid and previous != rid
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == fx.selector
                fx.no_secrets(json.dumps(result))
            body = fx.take(cold=not previous)
            sid, previous = new_sid, rid
            history.append(('user', prompt))
            assert conversation(body['input']) == history and not body.get('tools')
            history.append(('assistant', reply))

        fx.replies.append(tool_events('read_file', {'path': fx.read_path.name}, 'call_web_unavailable'))
        with post('Do not run the ungranted tool.', new=True) as response:
            result = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in result)
        body = fx.take()
        assert conversation(body['input']) == [('user', 'Do not run the ungranted tool.')]
        assert not body.get('tools') and not opened()
        assert fx.read_value not in json.dumps(body) + json.dumps(result)


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    old, new = 'status: draft', 'status: updated'
    target.write_text(old + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', fx.pin, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 32, 140)) as tty:
        tty.expect_idle(timeout=5)
        for decision, prompt, reply in ((b'n', 'Consider the edit.', 'No change made.'),
                                       (b'y', 'Make the edit now.', 'Approved edit made.')):
            ident = f'call_chat_{len(history)}'
            arguments = dict(path=target.name, old_text=old, new_text=new)
            fx.replies.extend((call('edit_file', arguments, ident), answer(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == old + '\n'
            body = fx.take(cold=not history, pending=1)
            history.append(('user', prompt))
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(fresh=False)
            assert tool_names(follow) == {'edit_file', 'manage_workspace'} and conversation(follow['messages']) == history
            output = receipt(follow['messages'], ident, 'edit_file', arguments)
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == new + '\n'
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == old + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def exec_journey(fx):
    prompt, command = 'Suggest a fixture marker command.', 'printf fixture > must-not-run'
    blocked = fx.run('exec', '-p', fx.pin, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr
    fx.idle()
    for tag in (fx.tag, ''):
        # Same listener, token, workspace and selected model. A nearby config
        # without a label must not inherit a previously tagged caller binding.
        fx.tag = tag
        fx.configure()
        fx.replies.append(call('suggest_commands', {'suggestions': [
            {'command': command, 'explanation': 'Preview only.', 'likelihood': 9}]}, 'call_suggest'))
        result = fx.run('exec', '--print-only', '-n', '1', '-p', fx.pin, prompt)
        assert result.returncode == 0 and result.stdout == command + '\n', result
        body = fx.take()
        assert not (fx.workspace / 'must-not-run').exists()
        assert tool_names(body) == {'suggest_commands'}
        assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}
        assert prompt in conversation(body['messages'])[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    argv = [fx.binary, 'edit', '--no-session', '-p', fx.pin, '-f', TARGET, REQUEST]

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
            body = fx.take(cold=decision == b'n')
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body['input'])
            proposal = json.loads(content)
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
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    with Scoped(binary, 'grok', GROK_MODEL, '/responses', effort='high') as fixture:
        web_journey(fixture)
    with Scoped(binary, 'copilot', CHAT_MODEL, '/chat/completions') as fixture:
        chat_journey(fixture)
        exec_journey(fixture)
    with Scoped(binary, 'copilot', RESP_MODEL, '/responses') as fixture:
        edit_journey(fixture)
    print('PASS: tagged canonical streams preserve Web policy, PTY approval, print-only exec and explicit edit')
