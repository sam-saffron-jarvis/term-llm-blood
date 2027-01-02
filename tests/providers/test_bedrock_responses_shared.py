#!/usr/bin/env python3
"""Shared callers with delegated Bedrock Responses, on loopback only."""

from collections import deque
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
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
from test_model_switch_guardian import Chat, START, VERDICT, sse
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire


PROVIDER, NEARBY = 'bedrock', 'bedrock-neighbor'
MODEL = 'global.openai.gpt-6-luna'
SELECTOR = MODEL + '-high'
OTHER = 'global.openai.gpt-oss-120b-1:0'
PIN = f'{PROVIDER}:{SELECTOR}'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT, INACTIVE = '/fixture/bedrock', '/fixture/neighbor'
ENDPOINT = MOUNT + '/openai/v1/responses'
COMMAND = 'printf fixture > must-not-run'


class Delegated(Fixture):
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.caller = 'sk-tlp-' + secrets.token_hex(32)
        self.neighbor_key = 'synthetic-inactive-' + secrets.token_hex(12)
        self.allowed = [MODEL, SELECTOR, OTHER]
        self.granted = self.allowed[:]
        self.revision = 1
        self.replies = deque()
        self.trace = []
        self.reviews = None

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        AWS_EC2_METADATA_DISABLED='true',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: bedrock
    model: {SELECTOR}
    allowed_models: {json.dumps(self.allowed)}
  {NEARBY}:
    type: openai_compatible
    model: {SELECTOR}
    allowed_models: {json.dumps(self.allowed)}
    base_url: {self.provider_url}{INACTIVE}
    api_key: {self.neighbor_key}
proxy:
  url: {self.provider_url}
  token: {self.caller}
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
            def authorized(self, body=None):
                headers = self.record(fx.trace, body)
                return (headers.get('authorization') == ['Bearer ' + fx.caller]
                        and not {'proxy-authorization', 'x-api-key', 'x-amz-security-token', 'cookie'}
                        & headers.keys())

            def reject(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject

            def do_GET(self):
                if not self.authorized() or self.path != DISCOVERY:
                    return self.deny()
                return self.doc({'revision': fx.revision, 'providers': [
                    {'id': NEARBY, 'family': 'inference', 'config': {'allowed_models': fx.allowed},
                     'routes': [{'name': NEARBY, 'profile': 'openai-compatible',
                                 'local_prefix': INACTIVE + '/', 'websocket': False}]},
                    {'id': PROVIDER, 'family': 'inference', 'config': {'allowed_models': fx.granted},
                     'routes': [{'name': PROVIDER, 'profile': PROVIDER,
                                 'local_prefix': MOUNT + '/', 'websocket': False}]},
                ]})

            def do_POST(self):
                try:
                    n = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(n)) if 0 < n <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if self.path == INACTIVE + '/chat/completions' and fx.reviews is not None:
                    headers = self.record(fx.reviews, body)
                    if (headers.get('authorization') != ['Bearer ' + fx.neighbor_key]
                            or len(fx.trace) != 2 or len(fx.reviews) != 1):
                        return self.deny()
                    return self.reply(200, sse({'content': json.dumps(VERDICT)}), 'text/event-stream')
                if (not self.authorized(body) or self.path != ENDPOINT or not isinstance(body, dict)
                        or body.get('model') != MODEL or not fx.replies):
                    # Also rejects redirects or absolute-form egress requests sent to the sink.
                    return self.deny()
                self.reply(200, wire(fx.replies.popleft()), 'text/event-stream')

        return Peer

    def no_secrets(self, data):
        if isinstance(data, bytes):
            data = data.decode(errors='replace')
        assert all(key not in data for key in (self.caller, self.neighbor_key, self.token)), (
            'synthetic fixture authority leaked')

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def take(self, *, fresh=True, inference=True, pending=0):
        rows, self.trace = self.trace, []
        actual = [(method, path) for method, path, _, _ in rows]
        expected = ([('GET', DISCOVERY)] if fresh else []) + ([('POST', ENDPOINT)] if inference else [])
        assert actual == expected and len(self.replies) == pending, (actual, expected)
        for _, _, headers, body in rows:
            assert headers.get('authorization') == ['Bearer ' + self.caller]
            self.no_secrets(json.dumps(body))
        if inference:
            body = rows[-1][-1]
            assert body['model'] == MODEL and body['stream'] is True and body['store'] is False
            assert body['reasoning'] == {'effort': 'high', 'summary': 'auto'}
            assert 'input' in body and not {'messages', 'previous_response_id'} & body.keys()
            return body

    def idle(self):
        assert not self.trace and not self.replies, [(method, path) for method, path, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def conversation(body):
    return [(item['role'], value if isinstance(value, str) else ''.join(part['text'] for part in value))
            for item in body['input'] if item.get('role') in ('user', 'assistant')
            and (value := item.get('content'))]


def tool_names(body):
    return {spec['name'] for spec in body.get('tools', [])}


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', PIN)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, override=None, *, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            if override is not None:
                data.update(provider=PROVIDER, model=SELECTOR)
                data.update(override)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember amber.', 'Noted amber.'), ('Which color?', 'Amber.')):
            for override in ({'provider': NEARBY}, {'model': OTHER}):
                with post('Reject a different startup pin.', override) as response:
                    assert response.status == 400, response.status
                fx.idle()
            if previous:
                fx.granted, fx.revision = [OTHER], fx.revision + 1
                with post('Do not send this turn after revocation.') as response:
                    denied = finish(events(response), 'response.failed')
                assert not text_of(denied)
                fx.no_secrets(json.dumps(denied))
                fx.take(inference=False)
                fx.granted, fx.revision = fx.allowed[:], fx.revision + 1
                history.append(('user', 'Do not send this turn after revocation.'))

            fx.replies.append(resp(reply))
            with post(prompt, {} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or sid == next_sid) and rid and rid != previous
                assert text_of(result) == reply
                assert result[-1]['response']['id'] == rid and result[-1]['response']['model'] == SELECTOR
                fx.no_secrets(json.dumps(result))
            body = fx.take()
            sid, previous = next_sid, rid
            history.append(('user', prompt))
            assert conversation(body) == history and not body.get('tools')
            history.append(('assistant', reply))

        prompt, reply = 'Start a separate conversation.', 'A fresh conversation.'
        fx.replies.append(resp(reply))
        with post(prompt, new=True) as response:
            result = finish(events(response), 'response.completed')
            assert response.headers['X-Session-ID'] not in ('', sid)
            assert text_of(result) == reply
        assert conversation(fx.take()) == [('user', prompt)]

        fx.replies.append(tool_events('read_file', {'path': fx.read_path.name}, 'call_web_unavailable'))
        with post('This continuation has no file tools.') as response:
            failed = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in failed)
        body = fx.take()
        assert conversation(body) == history + [('user', 'This continuation has no file tools.')]
        assert not body.get('tools') and not opened()
        assert fx.read_value not in json.dumps(body) + json.dumps(failed)


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    old, new = 'status: draft', 'status: updated'
    target.write_text(old + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', PIN, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 34, 140)) as tty:
        tty.expect_idle(timeout=5)
        for decision, prompt, reply in ((b'n', 'Consider the edit.', 'No change made.'),
                                       (b'y', 'Make the edit now.', 'Approved edit made.')):
            ident = f'call_chat_{len(history)}'
            arguments = dict(path=target.name, old_text=old, new_text=new)
            fx.replies.extend((tool_events('edit_file', arguments, ident), resp(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == old + '\n'
            # User-turn rebinding cadence is not part of this PTY contract.
            first = fx.take(fresh=len(fx.trace) > 1, pending=1)
            history.append(('user', prompt))
            assert tool_names(first) == {'edit_file', 'manage_workspace'} and conversation(first) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(fresh=False)
            assert tool_names(follow) == {'edit_file', 'manage_workspace'} and conversation(follow) == history
            invoke, receipt = follow['input'][-2:]
            assert invoke['type'] == 'function_call' and receipt['type'] == 'function_call_output'
            assert invoke['call_id'] == receipt['call_id'] == ident and invoke['name'] == 'edit_file'
            assert json.loads(invoke['arguments']) == arguments
            if decision == b'y':
                assert receipt['output'].startswith(f'Edited {target.resolve()}:')
                assert target.read_text(encoding='utf-8') == new + '\n'
            else:
                assert 'access denied' in receipt['output'].lower()
                assert target.read_text(encoding='utf-8') == old + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def exec_journey(fx):
    prompt = 'Suggest a fixture marker command.'
    blocked = fx.run('exec', '-p', PIN, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr
    fx.idle()
    fx.replies.append(tool_events('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'Only print this.', 'likelihood': 9}]}, 'call_exec'))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', PIN, prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    assert not (fx.workspace / 'must-not-run').exists()
    body = fx.take()
    assert tool_names(body) == {'suggest_commands'}
    assert body['tool_choice'] == {'type': 'function', 'name': 'suggest_commands'}
    assert prompt in conversation(body)[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    old = target.stat()
    argv = [fx.binary, 'edit', '--no-session', '-p', PIN, '-f', TARGET, REQUEST]

    def unchanged():
        stat = target.stat()
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (stat.st_ino, stat.st_mtime_ns, stat.st_mode) == (old.st_ino, old.st_mtime_ns, old.st_mode)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append(resp(PROPOSAL))
        with closing(EditPty(argv, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take()
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body)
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
    assert target.stat().st_mode == old.st_mode


def guardian_journey(fx):
    # A separate review must not disturb the foreground's single-turn binding.
    fx.reviews = []
    with fx.config.open('a', encoding='utf-8') as config:
        config.write(f'guardian:\n  provider: {NEARBY}\n  model: {SELECTOR}\n  timeout_seconds: 4\n')
    target = fx.workspace / 'review-denied.txt'
    reply = 'Review denied the edit.'
    fx.replies.extend([tool_events('write_file', {'path': target.name, 'content': 'no'}, 'call_review'), resp(reply)])
    args = [str(fx.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file', '--approval', 'auto']
    with Chat(args, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=SELECTOR, timeout=5)
        tty.send('Consider this synthetic write.')
        tty.expect(reply, idle_model=SELECTOR, timeout=7)
        tty.quit()
        fx.no_secrets(bytes(tty.output))
    assert not target.exists() and not fx.replies
    (_, _, headers, review), = fx.reviews
    assert headers['authorization'] == ['Bearer ' + fx.neighbor_key]
    assert fx.caller not in json.dumps(headers) and START in json.dumps(review['messages'])
    assert not review.get('tools') and 'prompt_cache_key' not in review
    fx.no_secrets(json.dumps(review))
    assert [(m, p) for m, p, _, _ in fx.trace] == [('GET', DISCOVERY), ('POST', ENDPOINT), ('POST', ENDPOINT)]
    first, resumed = [row[3] for row in fx.trace[1:]]
    assert first['prompt_cache_key'] and first['prompt_cache_key'] == resumed['prompt_cache_key']
    for _, _, headers, body in fx.trace:
        assert headers['authorization'] == ['Bearer ' + fx.caller]
        assert START not in json.dumps(body)
        fx.no_secrets(json.dumps(body))
    receipt, = [item for item in resumed['input'] if item.get('type') == 'function_call_output']
    denial = 'Error [PERMISSION_DENIED]: guardian denied this action: ' + VERDICT['rationale']
    assert receipt['call_id'] == 'call_review' and receipt['output'].startswith(denial), receipt
    fx.trace.clear()


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    with Delegated(Path(sys.argv[1])) as fixture:
        web_journey(fixture)
        chat_journey(fixture)
        exec_journey(fixture)
        edit_journey(fixture)
        guardian_journey(fixture)
    print('PASS: Bedrock Responses preserves Web admission, PTY tool approval, Guardian denial, print-only exec and explicit edit (loopback only)')
