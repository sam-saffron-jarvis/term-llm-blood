#!/usr/bin/env python3
"""Standalone scoped Grok on ordinary Web Responses, print-only exec, and edit.

All traffic is handled by a disposable loopback peer. This checks Blood's
shared callers and approval boundaries, not a live Grok service.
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
from opencode_fixture import answer, rcall, resp
from test_model_switch_guardian import Chat, START, VERDICT
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, request, text_of


PROVIDER = 'grok'
MODEL = 'grok-4.6'
TOKEN = 'synthetic-shared-proxy-token'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/custom/grok'
ENDPOINT = MOUNT + '/responses'
REVIEWER = 'reviewer'
REVIEW = '/review/v1/chat/completions'
REVIEW_AUTH = 'synthetic-review-key'


def tool_events(name, args, call_id):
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


class SharedFixture(Fixture):
    def _setup(self, root):
        self.trace = []
        self.replies = deque()
        self.admitted = MODEL
        super()._setup(root)

    def _handler(self):
        fx = self

        class Scoped(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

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

            def record(self, body=None):
                fx.trace.append((self.command, self.path, body))
                return self.headers.get_all('Authorization') == ['Bearer ' + TOKEN]

            def reject(self):
                # Includes CONNECT and absolute-form proxy requests: never forward.
                self.reply(403, b'{"error":"fixture does not forward traffic"}')

            def deny(self):
                self.record()
                self.reject()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = deny

            def do_GET(self):
                authorized = self.record()
                if not authorized:
                    return self.reject()
                if self.path == DISCOVERY:
                    body = {'revision': 1 if fx.admitted == MODEL else 2, 'providers': [
                        {'id': PROVIDER, 'family': 'inference', 'routes': [
                            {'name': PROVIDER, 'profile': PROVIDER, 'local_prefix': MOUNT + '/', 'websocket': False}],
                         'config': {'allowed_models': [fx.admitted]}}]}
                elif self.path == MOUNT + '/models':
                    body = {'data': [{'id': fx.admitted}]}
                else:
                    return self.reject()
                self.reply(200, json.dumps(body).encode())

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                if self.path == REVIEW:
                    fx.trace.append(('POST', self.path, body))
                    if (self.headers.get_all('Authorization') != ['Bearer ' + REVIEW_AUTH] or
                            self.headers.get('X-Grok-Session-Id') or not isinstance(body, dict) or
                            body.get('model') != REVIEWER or not fx.replies):
                        return self.reject()
                    rows = fx.replies.popleft()
                    payload = ''.join('data: ' + json.dumps(row) + '\n\n' for row in rows)
                    self.reply(200, (payload + 'data: [DONE]\n\n').encode(), 'text/event-stream')
                    return
                if (not self.record(body) or self.path != ENDPOINT or not isinstance(body, dict)
                        or body.get('model') != fx.admitted or not fx.replies):
                    return self.reject()
                rows = fx.replies.popleft()
                payload = ''.join('event: ' + row['type'] + '\ndata: ' + json.dumps(row) + '\n\n' for row in rows)
                self.reply(200, (payload + 'data: [DONE]\n\n').encode(), 'text/event-stream')

        return Scoped

    def configure(self, binary):
        isolated = self.root / 'standalone'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(binary, self.binary)
        self.env.update(PATH=str(isolated), TERM='xterm-256color',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        assert list(isolated.iterdir()) == [self.binary] and not self.binary.samefile(binary)
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    model: {MODEL}
    allowed_models: [{MODEL}]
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

    def run(self, *args):
        return subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)

    def take(self, *, dispatched=True):
        trace = [(method, path) for method, path, _ in self.trace]
        assert trace and trace[0] == ('GET', DISCOVERY), trace
        assert all(pair in {('GET', DISCOVERY), ('GET', MOUNT + '/models'), ('POST', ENDPOINT)}
                   for pair in trace), trace
        bodies = [body for method, _, body in self.trace if method == 'POST']
        self.trace.clear()
        if not dispatched:
            assert not bodies, trace
            return
        assert not self.replies, f'fixture response was not consumed: {trace}'
        body, = bodies
        assert body['model'] == MODEL and body['stream'] is True and body['store'] is False
        assert {'messages', 'previous_response_id'}.isdisjoint(body)
        assert TOKEN not in json.dumps(body) and self.token not in json.dumps(body)
        return body


def conversation(body):
    return [(item['role'], ''.join(part['text'] for part in item['content'])
             if isinstance(item['content'], list) else item['content']) for item in body['input']
            if item.get('role') in ('user', 'assistant')]


def json_journey(fx):
    reply = 'Standalone accounting confirmed.'
    fx.replies.append(resp(reply))
    result = fx.run('ask', '--json', '--no-search', '--no-session', '--tools', 'none', 'Test usage accounting.')
    assert result.returncode == 0, result
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records[0]['model'] == MODEL and records[-1]['type'] == 'done'
    assert ''.join(row['text'] for row in records if row['type'] == 'text.delta') == reply
    usage, = [row for row in records if row['type'] == 'usage']
    assert usage['input_tokens'] == 17 and usage['output_tokens'] == 3
    assert not fx.take().get('tools')


def exec_journey(fx):
    prompt = 'Suggest a synthetic marker command.'
    command = 'printf fixture > must-not-run'
    blocked = fx.run('exec', prompt)
    assert blocked.returncode != 0 and not blocked.stdout and not fx.trace
    fx.replies.append(tool_events('suggest_commands', {'suggestions': [
        {'command': command, 'explanation': 'preview only', 'likelihood': 9}]}, 'call_suggest'))
    result = fx.run('exec', '--print-only', '-n', '1', prompt)
    assert result.returncode == 0 and result.stdout == command + '\n', result
    assert not (fx.workspace / 'must-not-run').exists()
    body = fx.take()
    tool, = body['tools']
    assert tool['type'] == 'function' and tool['name'] == 'suggest_commands'
    assert body['tool_choice'] == {'type': 'function', 'name': 'suggest_commands'}
    assert prompt in conversation(body)[-1][1]


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    args = ['edit', '--no-session', '-f', TARGET, REQUEST]

    def unchanged():
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (target.stat().st_ino, target.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append(resp(PROPOSAL))
        with closing(EditPty([fx.binary, *args], fx.workspace, fx.env, 30, 110)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            for line in EXPECTED_DIFF.splitlines():
                assert line.encode() in tty.output
            unchanged()
            body = fx.take()
            assert not body.get('tools') and 'tool_choice' not in body
            (role, content), = conversation(body)
            proposal_input = json.loads(content)
            assert role == 'user' and proposal_input['target'] == TARGET
            assert proposal_input['request'] == REQUEST and proposal_input['snapshot'] == BEFORE
            tty.send(decision)
            code, _ = tty.finish()
            assert code == expected, (code, expected)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_ino != before.st_ino and target.stat().st_mode == before.st_mode


def web_journey(fx):
    previous = sid = ''
    history = []
    startup = ('-p', f'{PROVIDER}:{MODEL}')
    with (fx.serve(fx.binary, profile=False, base='/ui', extra=startup) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(data, session=''):
            return request(server, 'POST', '/v1/responses', token=fx.token, sid=session, payload=data)

        for prompt, reply in (('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')):
            invalid, _ = request_body('', 'Do not send this override.', previous=previous)
            invalid.update(model='grok-4-1-fast-reasoning')
            with post(invalid, sid) as (_, refused):
                assert refused.status == 400 and not fx.trace
            data, _ = request_body('', prompt, previous=previous)
            if previous:
                data.update(provider=PROVIDER, model=MODEL)
            fx.replies.append(resp(reply))
            with post(data, sid) as (_, response):
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or sid == new_sid) and rid and previous != rid
                sid, previous = new_sid, rid
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == MODEL
            body = fx.take()
            assert not body.get('tools') and 'tool_choice' not in body
            history.append(('user', prompt))
            assert conversation(body) == history
            history.append(('assistant', reply))

        # A fresh client session must neither inherit earlier messages nor gain
        # file access from a tool emitted by the peer without authorization.
        fx.replies.append(tool_events('read_file', {'path': fx.read_path.name}, 'call_web_read'))
        data, _ = request_body('', 'Do not run the unsolicited tool.')
        with post(data) as (_, response):
            result = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in result)
        body = fx.take()
        assert conversation(body) == [('user', 'Do not run the unsolicited tool.')]
        assert not body.get('tools') and not opened()

        # New proxy policy must be enforced even in the already established
        # session: a previous successful turn cannot grant a revoked model.
        fx.admitted = 'grok-4-1-fast-reasoning'
        data, _ = request_body('', 'Do not send this revoked turn.', previous=previous)
        with post(data, sid) as (_, response):
            finish(events(response), 'response.failed')
        fx.take(dispatched=False)


def guarded_chat(fx):
    target = fx.workspace / 'no-guardian-grant.txt'
    config = fx.config.read_text(encoding='utf-8').replace('proxy:\n', f'''  other:
    type: openai_compatible
    model: {REVIEWER}
    base_url: {fx.provider_url}/review/v1
    api_key: {REVIEW_AUTH}
guardian:
  provider: other
  model: {REVIEWER}
  timeout_seconds: 4
proxy:
''')
    fx.config.write_text(config, encoding='utf-8')
    denied, repeated = 'Kept the file unchanged.', 'Policy checked again.'
    fx.replies.extend([tool_events('write_file', {'path': target.name, 'content': 'not approved'}, 'call_denied'),
                       answer(json.dumps(VERDICT)), resp(denied), resp(repeated)])
    args = [str(fx.binary), 'chat', '--no-session', '--no-search', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', 'grok:' + MODEL]
    with Chat(args, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=MODEL, timeout=5)
        tty.send('Check that a write remains denied.')
        tty.expect(denied, idle_model=MODEL, timeout=7)
        tty.send('/model grok:forbidden')
        tty.expect('allowed_models', timeout=5)
        tty.send('Recheck the selected policy.')
        tty.expect(repeated, idle_model=MODEL, timeout=7)
        tty.quit()
    assert not target.exists() and not fx.replies
    assert [path for _, path, _ in fx.trace] == [DISCOVERY, ENDPOINT, REVIEW, ENDPOINT, DISCOVERY, ENDPOINT]
    initial, review, followup, fresh = [doc for method, _, doc in fx.trace if method == 'POST']
    assert review['model'] == REVIEWER and START in json.dumps(review['messages']) and not review.get('tools')
    assert START not in json.dumps(followup) and 'prompt_cache_key' not in review
    assert initial['prompt_cache_key'] == followup['prompt_cache_key'] != fresh['prompt_cache_key']
    receipt, = [item for item in followup['input'] if item['type'] == 'function_call_output']
    assert receipt['call_id'] == 'call_denied'
    denial = 'Error [PERMISSION_DENIED]: guardian denied this action: ' + VERDICT['rationale']
    assert receipt['output'].startswith(denial), receipt
    fx.trace.clear()


def check(binary):
    with SharedFixture() as fx:
        fx.configure(binary)
        json_journey(fx)
        exec_journey(fx)
        edit_journey(fx)
        guarded_chat(fx)
        web_journey(fx)
        assert not fx.replies and not fx.trace
        assert list(fx.binary.parent.iterdir()) == [fx.binary]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: standalone scoped Grok Guardian denial, chat and Web turn isolation, print-only exec, and edit approval')
