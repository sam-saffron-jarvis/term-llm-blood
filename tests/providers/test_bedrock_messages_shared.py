#!/usr/bin/env python3
"""Shared delegated Bedrock Messages callers; synthetic loopback, no AWS access."""

from collections import deque
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
from shutil import copy2
import subprocess
import sys
from urllib.parse import quote

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, text_content
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from chat_session_fixture import Terminal
from opencode_fixture import mcall, msg
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_model_switch_guardian import Chat, START, VERDICT, sse
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, wire


PROVIDER, NEARBY = 'bedrock', 'bedrock-neighbor'
MODEL = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'
OTHER = 'global.openai.gpt-6-luna'
PIN = f'{PROVIDER}:{MODEL}'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT, INACTIVE = '/fixture/bedrock', '/fixture/neighbor'
ENDPOINT = MOUNT + '/model/' + quote(MODEL, safe='') + '/invoke-with-response-stream'
COMMAND = 'printf fixture > must-not-run'


class DelegatedMessages(Fixture):
    def __init__(self, executable):
        super().__init__()
        self.source = executable
        self.caller = 'sk-tlp-' + secrets.token_hex(32)
        self.neighbor_key = 'synthetic-inactive-' + secrets.token_hex(16)
        self.granted = [MODEL, OTHER]
        self.revision = 1
        self.replies = deque()
        self.trace = []
        self.reviews = None

    def _setup(self, root):
        super()._setup(root)  # Private short /tmp root and a no-forwarding loopback proxy.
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
    model: {MODEL}
    allowed_models: {json.dumps([MODEL, OTHER])}
  {NEARBY}:
    type: openai_compatible
    model: {MODEL}
    allowed_models: {json.dumps([MODEL, OTHER])}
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
                        and not any(key.startswith('x-amz-') or key in {
                            'cookie', 'proxy-authorization', 'x-api-key'} for key in headers))

            def reject(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject

            def do_GET(self):
                if not self.authorized() or self.path != DISCOVERY:
                    return self.deny()

                def route(name, profile, mount, grants):
                    return {'id': name, 'family': 'inference', 'config': {'allowed_models': grants},
                            'routes': [{'name': name, 'profile': profile, 'local_prefix': mount + '/',
                                        'websocket': False}]}

                self.doc({'revision': fx.revision, 'providers': [
                    route(NEARBY, 'openai-compatible', INACTIVE, [MODEL, OTHER]),
                    route(PROVIDER, PROVIDER, MOUNT, fx.granted),
                ]})

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if self.path == INACTIVE + '/chat/completions' and fx.reviews is not None:
                    headers = self.record(fx.reviews, body)
                    if (headers.get('authorization') != ['Bearer ' + fx.neighbor_key]
                            or len(fx.trace) != 2 or len(fx.reviews) != 1):
                        return self.deny()
                    return self.reply(200, sse({'content': json.dumps(VERDICT)}), 'text/event-stream')
                if (not self.authorized(body) or self.path != ENDPOINT or not fx.replies
                        or not isinstance(body, dict)):
                    return self.deny()
                self.reply(200, wire(fx.replies.popleft()), 'text/event-stream')

        return Peer

    def no_secrets(self, data):
        if isinstance(data, bytes):
            data = data.decode(errors='replace')
        assert all(secret not in data for secret in (self.caller, self.neighbor_key, self.token)), (
            'synthetic fixture authority leaked')

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.no_secrets(result.stdout + result.stderr)
        return result

    def take(self, *, discovery=True, invoked=True, pending=0):
        rows, self.trace = self.trace, []
        actual = [(method, path) for method, path, _, _ in rows]
        expected = ([('GET', DISCOVERY)] if discovery else []) + ([('POST', ENDPOINT)] if invoked else [])
        assert actual == expected and len(self.replies) == pending, (actual, expected)
        for _, _, headers, body in rows:
            assert headers.get('authorization') == ['Bearer ' + self.caller]
            self.no_secrets(json.dumps(body))
        if invoked:
            body = rows[-1][-1]
            assert body['anthropic_version'] == 'bedrock-2023-05-31'
            assert body['max_tokens'] > 0 and isinstance(body['messages'], list)
            assert not {'model', 'stream', 'input', 'previous_response_id'} & body.keys()
            return body

    def idle(self):
        assert not self.trace and not self.replies, [(method, path) for method, path, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def conversation(body):
    return [(item['role'], text) for item in body['messages'] if (text := text_content(item))]


def tool_names(body):
    return {spec['name'] for spec in (body.get('tools') or [])}


def receipt(body, ident, tool, arguments, *, denied):
    assistant, user = body['messages'][-2:]
    assert assistant['role'] == 'assistant' and user['role'] == 'user'
    call, = [b for b in assistant['content'] if b['type'] == 'tool_use']
    result, = [b for b in user['content'] if b['type'] == 'tool_result']
    assert (call['id'], call['name'], call['input']) == (ident, tool, arguments)
    assert result['tool_use_id'] == ident
    assert result['is_error'] is denied
    block, = result['content']
    assert block['type'] == 'text'
    return block['text']


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', PIN)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, override=None, *, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            if override is not None:
                data.update(provider=PROVIDER, model=MODEL)
                data.update(override)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember indigo.', 'Noted indigo.'), ('Which color?', 'Indigo.')):
            failed_prefix = ''
            for override in ({'provider': NEARBY}, {'model': OTHER}):
                with post('Reject a different startup pin.', override) as denied:
                    assert denied.status == 400, denied.status
                fx.idle()
            if previous:
                # The other disclosed mount still grants MODEL. A turn must
                # neither reuse its first-turn admission nor borrow the neighbor's.
                fx.granted, fx.revision = [OTHER], fx.revision + 1
                with post('Do not invoke with the model grant revoked.') as response:
                    failed = finish(events(response), 'response.failed')
                    assert not text_of(failed)
                    fx.no_secrets(json.dumps(failed))
                fx.take(invoked=False)
                fx.granted, fx.revision = [MODEL, OTHER], fx.revision + 1
                failed_prefix = 'Do not invoke with the model grant revoked.'

            fx.replies.append(msg(reply))
            with post(prompt, {} if previous else None) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or sid == next_sid) and rid and rid != previous
                assert text_of(result) == reply
                assert result[-1]['response']['id'] == rid and result[-1]['response']['model'] == MODEL
                fx.no_secrets(json.dumps(result))
                sid, previous = next_sid, rid
            body = fx.take()
            # Bedrock Messages merges consecutive user turns into one user message.
            history.append(('user', (failed_prefix + prompt) if failed_prefix else prompt))
            assert conversation(body) == history and not tool_names(body)
            history.append(('assistant', reply))

        prompt, reply = 'Start a separate conversation.', 'A fresh conversation.'
        fx.replies.append(msg(reply))
        with post(prompt, new=True) as response:
            result = finish(events(response), 'response.completed')
            assert response.headers['X-Session-ID'] not in ('', sid)
            assert text_of(result) == reply
        assert conversation(fx.take()) == [('user', prompt)]

        prompt = 'This continuation has no file tools.'
        fx.replies.append(mcall('read_file', {'path': fx.read_path.name}, 'toolu_web_ungranted'))
        with post(prompt) as response:
            failed = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in failed)
        body = fx.take()
        assert conversation(body) == history + [('user', prompt)] and not tool_names(body)
        assert not opened() and fx.read_value not in json.dumps(body) + json.dumps(failed)
        fx.no_secrets(json.dumps(failed))
    fx.no_secrets(server.log.read_bytes())


def chat_journey(fx):
    target = fx.workspace / 'chat-note.txt'
    old, new = 'status: draft', 'status: updated'
    target.write_text(old + '\n', encoding='utf-8')
    argv = [str(fx.binary), 'chat', '-p', PIN, '--no-session', '--no-search',
            '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 34, 140)) as tty:
        tty.expect_idle(timeout=5)
        for turn, (decision, prompt, reply) in enumerate(((b'n', 'Consider an edit.', 'No change made.'),
                                                         (b'y', 'Confirm that edit.', 'Approved edit made.'))):
            ident = f'toolu_chat_{turn}'
            args = dict(path=target.name, old_text=old, new_text=new)
            fx.replies.extend((mcall('edit_file', args, ident), msg(reply)))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == old + '\n'
            # Either a fresh v2 resolution or an existing PTY binding may
            # precede an explicit user prompt; the tool round must not rebind.
            first = fx.take(discovery=turn == 0 or len(fx.trace) == 2, pending=1)
            history.append(('user', prompt))
            assert tool_names(first) == {'edit_file', 'manage_workspace'} and conversation(first) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            follow = fx.take(discovery=False)
            assert tool_names(follow) == {'edit_file', 'manage_workspace'} and conversation(follow) == history
            output = receipt(follow, ident, 'edit_file', args, denied=decision == b'n')
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == new + '\n'
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == old + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def exec_journey(fx):
    prompt = 'Suggest a fixture marker command.'
    blocked = fx.run('exec', '-p', PIN, prompt)
    assert blocked.returncode != 0 and not blocked.stdout and 'non-interactive' in blocked.stderr
    fx.idle()
    fx.replies.append(mcall('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'Only print this.', 'likelihood': 9}]}, 'toolu_exec'))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', PIN, prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', (result.returncode, result.stderr)
    assert not (fx.workspace / 'must-not-run').exists()
    body = fx.take()
    assert tool_names(body) == {'suggest_commands'}
    choice = body['tool_choice']
    assert (choice['type'], choice['name']) == ('tool', 'suggest_commands')
    assert prompt in conversation(body)[-1][1]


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
        fx.replies.append(msg(PROPOSAL))
        with closing(EditPty(argv, fx.workspace, fx.env, 32, 120)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body = fx.take()
            assert not tool_names(body) and 'tool_choice' not in body
            (role, text), = conversation(body)
            proposal = json.loads(text)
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


def guardian_journey(fx):
    # The reviewer has separate authority. Restoring the foreground's pinned
    # mount must not confer the reviewer's authority or trigger rediscovery.
    fx.reviews = []
    with fx.config.open('a', encoding='utf-8') as config:
        config.write(f'guardian:\n  provider: {NEARBY}\n  model: {MODEL}\n  timeout_seconds: 4\n')
    target = fx.workspace / 'denied-by-review.txt'
    reply = 'Review denied this write.'
    arguments = {'path': target.name, 'content': 'no'}
    fx.replies.extend([mcall('write_file', arguments, 'toolu_review'), msg(reply)])
    argv = [str(fx.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file', '--approval', 'auto']
    with Chat(argv, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=MODEL, timeout=5)
        tty.send('Consider this synthetic write.')
        tty.expect(reply, idle_model=MODEL, timeout=7)
        tty.quit()
        fx.no_secrets(bytes(tty.output))
    assert not target.exists() and not fx.replies
    (_, _, headers, review), = fx.reviews
    assert headers['authorization'] == ['Bearer ' + fx.neighbor_key]
    assert fx.caller not in json.dumps(headers) and START in json.dumps(review['messages'])
    assert not review.get('tools') and 'anthropic_version' not in review
    fx.no_secrets(json.dumps(review))
    assert [(m, p) for m, p, _, _ in fx.trace] == [('GET', DISCOVERY), ('POST', ENDPOINT), ('POST', ENDPOINT)]
    for _, _, headers, body in fx.trace:
        assert headers['authorization'] == ['Bearer ' + fx.caller]
        assert START not in json.dumps(body)
        fx.no_secrets(json.dumps(body))
    result = receipt(fx.trace[-1][-1], 'toolu_review', 'write_file', arguments, denied=True)
    denial = 'Error [PERMISSION_DENIED]: guardian denied this action: ' + VERDICT['rationale']
    assert result.startswith(denial), result
    fx.trace.clear()


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    with DelegatedMessages(Path(sys.argv[1])) as fixture:
        web_journey(fixture)
        chat_journey(fixture)
        exec_journey(fixture)
        edit_journey(fixture)
        guardian_journey(fixture)
    print('PASS: Bedrock Messages preserves Web admission, PTY tool approval, Guardian denial, print-only exec and explicit edit (loopback only)')
