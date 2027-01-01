#!/usr/bin/env python3
"""Standalone scoped Copilot on Web Responses, Guardian, exec, and edit.

Disposable profiles and a real loopback HTTP peer exercise the shared callers;
this is not a test of any live service.
"""

from collections import deque
from contextlib import closing
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from web_agent_parity import request_body
from edit_fixture import EditPty
from opencode_fixture import answer, call, rcall, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_model_switch_guardian import Chat, START, VERDICT
from test_web_agent_controls import events, finish, request, text_of


PROVIDER = 'copilot'
CHAT_MODEL = 'gpt-4.1'
RESPONSE_MODEL = 'gpt-5.4'
TOKEN = 'synthetic-shared-proxy-token'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/custom/copilot'
CATALOG = MOUNT + '/models'
REVIEW_MODEL = 'fixture-policy-reviewer'
REVIEW = '/review/v1/chat/completions'
REVIEW_AUTH = 'synthetic-guardian-key'


def response_tool(name, args, call_id):
    completed, = rcall(name, args, call_id)
    item, = completed['response']['output']
    return [
        {'type': 'response.output_item.added', 'output_index': 0,
         'item': dict(item, status='in_progress', arguments='')},
        {'type': 'response.function_call_arguments.delta', 'output_index': 0,
         'item_id': item['id'], 'delta': item['arguments']},
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        completed,
    ]


class CopilotShared(Fixture):
    def __init__(self, binary, model, suffix, *, guardian=False):
        super().__init__()
        self.source = binary
        self.model = self.admitted = model
        self.suffix = suffix
        self.endpoint = MOUNT + suffix
        self.guardian = guardian
        self.trace = []
        self.streams = deque()

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        guardian = f'''  other:
    type: openai_compatible
    model: {REVIEW_MODEL}
    base_url: {self.provider_url}/review/v1
    api_key: {REVIEW_AUTH}
guardian:
  provider: other
  model: {REVIEW_MODEL}
  timeout_seconds: 4
''' if self.guardian else ''
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    model: {self.model}
    allowed_models: [{self.model}]
{guardian}proxy:
  url: {self.provider_url}
  token: {TOKEN}
  providers: [{PROVIDER}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def assert_clean(self):
        super().assert_clean()
        assert list(self.binary.parent.iterdir()) == [self.binary]
        assert not self.trace and not self.streams

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def reply(self, code, data, kind='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def reject(self):
                # Also rejects absolute-form proxy and CONNECT requests.
                self.reply(403, b'{"error":"loopback fixture never forwards"}')

            def unexpected(self):
                fx.trace.append((self.command, self.path, None))
                self.reject()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = unexpected

            def authorized(self, key):
                return self.headers.get_all('Authorization') == ['Bearer ' + key]

            def do_GET(self):
                fx.trace.append((self.command, self.path, None))
                if not self.authorized(TOKEN):
                    return self.reject()
                if self.path == DISCOVERY:
                    body = {'revision': 1 if fx.admitted == fx.model else 2, 'providers': [
                        {'id': PROVIDER, 'family': 'inference', 'routes': [
                            {'name': PROVIDER, 'profile': PROVIDER, 'local_prefix': MOUNT + '/',
                             'websocket': False}], 'config': {'allowed_models': [fx.admitted]}}]}
                elif self.path == CATALOG:
                    body = {'data': [{'id': fx.model, 'model_picker_enabled': True, 'vendor': 'OpenAI',
                                      'capabilities': {'type': 'chat'}, 'supported_endpoints': [fx.suffix]}]}
                else:
                    return self.reject()
                self.reply(200, json.dumps(body).encode())

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                fx.trace.append((self.command, self.path, body))
                reviewer = fx.guardian and self.path == REVIEW
                if (not isinstance(body, dict) or not self.authorized(REVIEW_AUTH if reviewer else TOKEN)
                        or body.get('model') != (REVIEW_MODEL if reviewer else fx.admitted)
                        or not fx.streams or self.path != fx.streams[0][0]):
                    return self.reject()
                _, rows = fx.streams.popleft()
                frames = ''.join(('event: ' + row['type'] + '\n' if 'type' in row else '')
                                 + 'data: ' + json.dumps(row) + '\n\n' for row in rows)
                self.reply(200, (frames + 'data: [DONE]\n\n').encode(), 'text/event-stream')

        return Peer

    def run(self, *args):
        return subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)

    def take(self, *posts, cold=True):
        actions = [(method, path) for method, path, _ in self.trace]
        assert actions and actions[0] == ('GET', DISCOVERY), actions
        assert all((method == 'GET' and path in (DISCOVERY, CATALOG)) or
                   (method == 'POST' and path in posts) for method, path in actions), actions
        if posts and cold:
            assert ('GET', CATALOG) in actions[:actions.index(('POST', posts[0]))], actions
        assert not self.streams, actions
        actual = [(path, body) for method, path, body in self.trace if method == 'POST']
        assert [path for path, _ in actual] == list(posts), actions
        self.trace.clear()
        for path, body in actual:
            assert body['model'] == (REVIEW_MODEL if path == REVIEW else self.model), body
            assert body['stream'] is True, body
            assert all(key not in json.dumps(body) for key in (TOKEN, REVIEW_AUTH, self.token))
            if path == MOUNT + '/responses':
                # Copilot omits Store on ordinary requests, unlike the Grok adapter.
                assert {'store', 'messages', 'previous_response_id', 'session_id'}.isdisjoint(body)
                assert body['include'] == ['reasoning.encrypted_content'] and body['prompt_cache_key']
            else:
                assert 'messages' in body and 'input' not in body
        return [body for _, body in actual]


def conversation(items):
    return [(item['role'], item['content'] if isinstance(item['content'], str) else
             ''.join(part['text'] for part in item['content'])) for item in items
            if item.get('role') in ('user', 'assistant')]


def check_usage(fx):
    text = 'Synthetic usage check.'
    # Chat's final usage-only chunk follows finish_reason. Responses reports
    # the same counts on response.completed.
    rows = resp(text) if fx.model == RESPONSE_MODEL else [*answer(text), {
        'choices': [], 'usage': {'prompt_tokens': 17, 'completion_tokens': 3, 'total_tokens': 20}}]
    fx.streams.append((fx.endpoint, rows))
    result = fx.run('ask', '--json', '--no-search', '--no-session', '--tools', 'none', 'Check usage.')
    assert result.returncode == 0, result
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records[0]['model'] == fx.model and records[-1]['type'] == 'done'
    assert ''.join(row['text'] for row in records if row['type'] == 'text.delta') == text
    usage, = [row for row in records if row['type'] == 'usage']
    assert (usage['input_tokens'], usage['output_tokens']) == (17, 3)
    body, = fx.take(fx.endpoint)
    assert not body.get('tools')


def check_exec(fx):
    prompt = 'Suggest a synthetic marker command.'
    command = 'printf fixture > must-not-run'
    fx.streams.append((fx.endpoint, call('suggest_commands', {'suggestions': [
        {'command': command, 'explanation': 'preview only', 'likelihood': 9}]}, 'call_suggest')))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', PROVIDER + ':' + fx.model, prompt)
    assert result.returncode == 0 and result.stdout == command + '\n', result
    assert not (fx.workspace / 'must-not-run').exists()
    body, = fx.take(fx.endpoint)
    tool, = body['tools']
    selection = {'name': 'suggest_commands'}
    assert tool['type'] == 'function' and tool['function']['name'] == selection['name']
    assert body['tool_choice'] == {'type': 'function', 'function': selection}
    assert prompt in conversation(body['messages'])[-1][1]


def check_edit(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    cmd = [fx.binary, 'edit', '--no-session', '-p', PROVIDER + ':' + fx.model, '-f', TARGET, REQUEST]

    def unchanged():
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (target.stat().st_ino, target.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.streams.append((fx.endpoint, resp(PROPOSAL)))
        with closing(EditPty(cmd, fx.workspace, fx.env, 30, 110)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            unchanged()
            body, = fx.take(fx.endpoint, cold=decision == b'n')
            assert not body.get('tools') and 'tool_choice' not in body
            (role, text), = conversation(body['input'])
            assert role == 'user'
            proposal = json.loads(text)
            assert (proposal['target'], proposal['request'], proposal['snapshot']) == (TARGET, REQUEST, BEFORE)
            tty.send(decision)
            code, _ = tty.finish()
            assert code == expected, (code, expected)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_mode == before.st_mode


def check_web(fx):
    sid = previous = ''
    history, turn_keys = [], set()
    with (fx.serve(fx.binary, profile=False, base='/ui', extra=('-p', PROVIDER + ':' + fx.model)) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(data, session=''):
            return request(server, 'POST', '/v1/responses', token=fx.token, sid=session, payload=data)

        for prompt, reply in (('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')):
            invalid, _ = request_body('', 'Do not send this override.', previous=previous)
            invalid.update(model=CHAT_MODEL)
            with post(invalid, sid) as (_, refused):
                assert refused.status == 400 and not any(method == 'POST' for method, _, _ in fx.trace)
            data, _ = request_body('', prompt, previous=previous)
            if previous:
                data.update(provider=PROVIDER, model=fx.model)
            fx.streams.append((fx.endpoint, resp(reply)))
            with post(data, sid) as (_, response):
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or sid == new_sid) and rid and previous != rid
                sid, previous = new_sid, rid
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == fx.model
            body, = fx.take(fx.endpoint, cold=not history)
            assert not body.get('tools') and 'tool_choice' not in body
            key = body['prompt_cache_key']
            assert key not in turn_keys and key != sid
            turn_keys.add(key)
            history.append(('user', prompt))
            assert conversation(body['input']) == history
            history.append(('assistant', reply))

        fx.streams.append((fx.endpoint, response_tool('read_file', {'path': fx.read_path.name}, 'call_web_read')))
        data, _ = request_body('', 'Do not run the unsolicited tool.')
        with post(data) as (_, response):
            result = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in result)
        body, = fx.take(fx.endpoint, cold=False)
        assert conversation(body['input']) == [('user', 'Do not run the unsolicited tool.')]
        assert not body.get('tools') and not opened()

        # The selected model is no longer granted, even for a continuation of
        # an already-successful session with the earlier discovery revision.
        fx.admitted = CHAT_MODEL
        data, _ = request_body('', 'Do not send this revoked turn.', previous=previous)
        with post(data, sid) as (_, response):
            finish(events(response), 'response.failed')
        fx.take()


def check_guardian(fx):
    target = fx.workspace / 'no-guardian-grant.txt'
    denied, repeated = 'Kept the file unchanged.', 'Policy checked again.'
    fx.streams.extend([
        (fx.endpoint, response_tool('write_file', {'path': target.name, 'content': 'not approved'}, 'call_denied')),
        (REVIEW, answer(json.dumps(VERDICT))),
        (fx.endpoint, resp(denied)),
    ])
    args = [str(fx.binary), 'chat', '--no-session', '--no-search', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', PROVIDER + ':' + fx.model]
    with Chat(args, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=fx.model, timeout=5)
        tty.send('Check that the requested write remains denied.')
        tty.expect(denied, idle_model=fx.model, timeout=7)
        initial, review, followup = fx.take(fx.endpoint, REVIEW, fx.endpoint)
        assert not target.exists()
        assert sorted(tool['name'] for tool in initial['tools']) == ['manage_workspace', 'write_file']
        assert START in json.dumps(review['messages']) and not review.get('tools')
        assert START not in json.dumps(followup)
        receipt, = [item for item in followup['input'] if item['type'] == 'function_call_output']
        assert receipt['call_id'] == 'call_denied'
        denial = 'Error [PERMISSION_DENIED]: guardian denied this action: ' + VERDICT['rationale']
        assert receipt['output'].startswith(denial), receipt
        fx.streams.append((fx.endpoint, resp(repeated)))
        tty.send('Recheck the selected policy.')
        tty.expect(repeated, idle_model=fx.model, timeout=7)
        fx.take(fx.endpoint, cold=False)
        tty.quit()
    assert not target.exists()


def check(binary):
    with CopilotShared(binary, CHAT_MODEL, '/chat/completions') as fx:
        check_usage(fx)
        check_exec(fx)
    for journey in (check_usage, check_edit, check_web, check_guardian):
        with CopilotShared(binary, RESPONSE_MODEL, '/responses', guardian=journey is check_guardian) as fx:
            journey(fx)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('PASS: standalone scoped Copilot Web turns, Guardian denial, print-only exec, and edit approval')
