#!/usr/bin/env python3
"""Shared exec, edit and two-turn Web Responses using only a copied CLI and loopback."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from opencode_fixture import call, rcall, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of


PROVIDER = 'opencode-go'
RESPONSE_MODEL = 'fixture-b8f-web-responses'
CHAT_MODEL = 'fixture-b8f-exec-chat'
PROXY_TOKEN = 'synthetic-b8f-shared-proxy-token'
DIRECT_KEY = 'synthetic-b8f-shared-inactive-direct-key'
DIRECT_HEADER = 'synthetic-b8f-shared-direct-header'
MOUNT = '/fixture/b8f-scope'
DISCOVERY = '/_proxy/client/v2/providers'
COMMAND = 'printf fixture > must-not-run'


def discovery():
    # Go derives the related Messages/Gemini subroots from this parent.
    return {'revision': 11, 'providers': [{'id': PROVIDER, 'family': 'inference', 'routes': [
        {'name': PROVIDER, 'profile': PROVIDER, 'local_prefix': MOUNT + '/', 'websocket': False},
    ]}]}


def wire(events, *, responses=True):
    lines = [(f"event: {item['type']}\n" if responses else '') + 'data: ' + json.dumps(item) + '\n\n'
             for item in events]
    if not responses:
        lines.append('data: [DONE]\n\n')
    return ''.join(lines).encode()


def tool_events(name, args, ident):
    completed, = rcall(name, args, ident)
    item, = completed['response']['output']
    return [{'type': 'response.output_item.added', 'output_index': 0,
             'item': dict(item, status='in_progress', arguments='')},
            {'type': 'response.function_call_arguments.delta', 'output_index': 0,
             'item_id': item['id'], 'delta': item['arguments']},
            {'type': 'response.output_item.done', 'output_index': 0, 'item': item}, completed]


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, code, body, mime='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def doc(self, data):
        self.reply(200, json.dumps(data).encode())

    def deny(self):
        self.reply(403, b'{"error":"fixture does not forward traffic"}')

    do_CONNECT = do_HEAD = do_PUT = deny

    def record(self, log, body=None):
        headers = {key.lower(): self.headers.get_all(key) for key in self.headers.keys()}
        log.append((self.command, self.path, headers, body))
        return headers


class SharedFixture(Fixture):
    """Retain the B6a short private /tmp home, workspace and server lifecycle."""

    def _setup(self, root):
        self.scoped = []
        self.public = []
        self.replies = []
        super()._setup(root)

    def _handler(self):
        fx = self

        class Scoped(Handler):
            def do_GET(self):
                headers = self.record(fx.scoped)
                if headers.get('authorization') != ['Bearer ' + PROXY_TOKEN]:
                    return self.deny()
                if self.path == DISCOVERY:
                    return self.doc(discovery())
                if self.path == MOUNT + '/models':
                    # Availability is authoritative for IDs, not family metadata.
                    return self.doc({'data': [{'id': RESPONSE_MODEL, 'protocol': 'chat'}, {'id': CHAT_MODEL}]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1048576 else None
                except ValueError:
                    body = None
                headers = self.record(fx.scoped, body)
                if (not isinstance(body, dict) or headers.get('authorization') != ['Bearer ' + PROXY_TOKEN]
                        or not fx.replies or self.path != fx.replies[0][0]):
                    return self.deny()
                _, data = fx.replies.pop(0)
                self.reply(200, data, 'text/event-stream')

            def deny(self):
                if self.command not in ('GET', 'POST'):
                    self.record(fx.scoped)
                super().deny()

            do_CONNECT = do_HEAD = do_PUT = deny

        return Scoped

    @contextmanager
    def public_peer(self):
        fx = self

        class Public(Handler):
            def deny(self):
                self.record(fx.public)
                super().deny()

            do_CONNECT = do_HEAD = do_PUT = do_POST = deny

            def do_GET(self):
                if self.path != '/public/api.json':
                    return self.deny()
                self.record(fx.public)
                self.doc({PROVIDER: {'npm': '@ai-sdk/openai-compatible', 'models': {
                    RESPONSE_MODEL: {'id': RESPONSE_MODEL, 'provider': {'npm': '@ai-sdk/openai'}},
                    CHAT_MODEL: {'id': CHAT_MODEL},
                }}})

        with ThreadingHTTPServer(('127.0.0.1', 0), Public) as listener:
            self.env['OPENCODE_CATALOG_BASE_URL'] = f'http://127.0.0.1:{listener.server_port}/public'
            runner = threading.Thread(target=listener.serve_forever, args=(0.025,), daemon=True)
            runner.start()
            try:
                yield
            finally:
                listener.shutdown()
                runner.join(timeout=3)

    def configure(self, binary):
        isolated = self.root / 'bin'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(binary, self.binary)
        self.env.update(PATH=str(isolated), TERM='xterm-256color')
        assert list(isolated.iterdir()) == [self.binary] and not self.binary.samefile(binary)
        text = self.config.read_text(encoding='utf-8').split('serve:', 1)[1]
        self.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    model: {RESPONSE_MODEL}
    allowed_models: [{RESPONSE_MODEL}, {CHAT_MODEL}]
    api_key: {DIRECT_KEY}
    base_url: {self.provider_url}/inactive-direct
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
proxy:
  url: {self.provider_url}
  token: {PROXY_TOKEN}
  providers: [{PROVIDER}]
serve:{text}''', encoding='utf-8')
        self.config.chmod(0o600)

    def redact_check(self, data):
        if isinstance(data, str):
            data = data.encode()
        assert not any(marker.encode() in data for marker in (self.token, PROXY_TOKEN, DIRECT_KEY, DIRECT_HEADER)), (
            'fixture credential or configured header leaked')

    def run(self, *args):
        result = subprocess.run([self.binary, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
        self.redact_check(result.stdout + result.stderr)
        return result

    def take(self, path):
        trace = [(method, url) for method, url, _, _ in self.scoped]
        resolution = [('GET', DISCOVERY), ('GET', MOUNT + '/models')]
        assert trace == resolution + [('POST', path)], trace
        for method, _, headers, body in self.scoped:
            assert headers.get('authorization') == ['Bearer ' + PROXY_TOKEN], 'wrong scoped authorization'
            assert 'x-fixture-direct' not in headers, 'inactive direct header crossed into scope'
            self.redact_check(json.dumps(body))
            if method == 'GET':
                assert body is None
        assert len(self.public) == 1, self.public
        for method, url, headers, body in self.public:
            assert (method, url, body) == ('GET', '/public/api.json', None)
            prohibited = {'authorization', 'x-api-key', 'x-goog-api-key', 'proxy-authorization',
                          'x-opencode-client', 'x-opencode-session', 'session_id', 'cookie', 'x-fixture-direct'}
            assert not prohibited & headers.keys(), 'public catalog received private attribution'
            self.redact_check(json.dumps(headers))
        assert not self.replies, 'missing provider submission'
        posts = [(headers, body) for method, _, headers, body in self.scoped if method == 'POST']
        self.scoped.clear()
        self.public.clear()
        return posts


def exec_journey(fx):
    prompt = 'Suggest a synthetic marker command.'
    for args, reason in (([], 'non-interactive'), (['--auto-pick'], 'TERM_LLM_ALLOW_AUTORUN'),
                         (['--print-only', '-p', PROVIDER + ':blocked'], 'allowed_models')):
        result = fx.run('exec', *args, prompt)
        assert result.returncode == 1 and reason in result.stderr and not result.stdout, result
        assert not fx.scoped and not fx.public
    script = call('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'fixture preview only', 'likelihood': 9}]})
    path = MOUNT + '/chat/completions'
    fx.replies.append((path, wire(script, responses=False)))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', f'{PROVIDER}:{CHAT_MODEL}', prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', (result.returncode, result.stderr, fx.scoped)
    assert not (fx.workspace / 'must-not-run').exists()
    (_, body), = fx.take(path)
    tool, = body['tools']
    assert body['model'] == CHAT_MODEL and body['stream'] is True and 'input' not in body
    assert tool['function']['name'] == 'suggest_commands' and prompt in body['messages'][-1]['content']
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}


def content(item):
    value = item['content']
    return value if isinstance(value, str) else ''.join(part['text'] for part in value)


def responses(body):
    assert body['model'] == RESPONSE_MODEL and body['stream'] is True and body['store'] is False
    assert {'messages', 'previous_response_id'}.isdisjoint(body)
    return body['input']


def edit_journey(fx):
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    target.chmod(0o640)
    before = target.stat()
    args = ['edit', '--no-session', '-p', f'{PROVIDER}:{RESPONSE_MODEL}', '-f', TARGET, REQUEST]
    endpoint = MOUNT + '/responses'

    def unchanged():
        assert target.read_text(encoding='utf-8') == BEFORE
        assert (target.stat().st_ino, target.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    def check_request():
        (_, body), = fx.take(endpoint)
        assert not body.get('tools') and 'tool_choice' not in body
        user, = (item for item in responses(body) if item.get('role') == 'user')
        request = json.loads(content(user))
        assert request['target'] == TARGET and request['request'] == REQUEST and request['snapshot'] == BEFORE
        assert request['read_only_context'] == ''

    result = fx.run(*args, '--tools=all')
    assert result.returncode == 1 and not fx.scoped and not fx.public
    fx.replies.append((endpoint, wire(tool_events('read_file', {'path': TARGET}, 'call_unrequested'))))
    result = fx.run(*args, '--dry-run')
    assert result.returncode == 1 and 'unexpected tool call' in result.stderr and not result.stdout, result
    unchanged()
    check_request()
    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append((endpoint, wire(resp(PROPOSAL))))
        with closing(EditPty([fx.binary, *args], fx.workspace, fx.env, 30, 110)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            for line in EXPECTED_DIFF.splitlines():
                assert line.encode() in tty.output
            unchanged()
            check_request()
            tty.send(decision)
            code, raw = tty.finish()
            fx.redact_check(raw)
            assert code == expected, (code, expected)
        if decision == b'n':
            unchanged()
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert target.stat().st_ino != before.st_ino and target.stat().st_mode == before.st_mode


def web_journey(fx):
    endpoint = MOUNT + '/responses'
    expected_history = []
    previous = sid = ''
    with fx.serve(fx.binary, profile=False) as server, watch_effect(fx.read_path, opens=True) as opened:
        invalid, key = request_body('', 'Do not send this override.')
        invalid.update(model='blocked')
        with http(server, fx, 'POST', '/v1/responses', body=invalid, request_id=key) as rejected:
            assert rejected.status == 400 and not fx.scoped and not fx.public

        # Ordinary Web is intentionally tools-free. This request cannot read a
        # real fixture file, prompt for authority, or send a follow-up POST.
        fx.replies[:] = [(endpoint, wire(tool_events('read_file', {'path': fx.read_path.name}, 'call_web_block')))]
        data, key = request_body('', 'Reject the unsolicited tool.')
        with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as refused:
            rejected = finish(events(refused), 'response.failed')
            assert not any(e['type'].startswith(('response.approval.', 'response.tool_exec.')) for e in rejected)
        (_, blocked), = fx.take(endpoint)
        assert not blocked.get('tools') and not opened()

        old_config = fx.config.read_text(encoding='utf-8')
        for i, (prompt, reply) in enumerate((('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')), 1):
            fx.replies[:] = [(endpoint, wire(resp(reply)))]
            data, key = request_body('', prompt, previous=previous)
            data.update(provider=PROVIDER, model=RESPONSE_MODEL)
            with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
                result = finish(events(response), 'response.completed')
                new_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert new_sid and (not sid or sid == new_sid) and rid and previous != rid
                sid, previous = new_sid, rid
                fx.redact_check(json.dumps(result))
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                assert result[-1]['response']['model'] == RESPONSE_MODEL

            # Same client key and exact request body cannot start another dispatch.
            with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as duplicate:
                assert duplicate.status == 409, duplicate.status
            (headers, upstream), = fx.take(endpoint)
            assert headers['session_id'] == headers['x-opencode-session'] and headers['session_id'][0]
            assert not upstream.get('tools') and 'tool_choice' not in upstream
            expected_history.append(('user', prompt))
            assert [(item['role'], content(item)) for item in responses(upstream)
                    if item.get('role') not in ('system', 'developer')] == expected_history
            expected_history.append(('assistant', reply))
            assert not opened()
            if i == 1:
                # The running service continues from its original policy snapshot.
                fx.config.write_text(old_config.replace(PROXY_TOKEN, 'synthetic-b8f-retarget-trap-token')
                                     .replace('allowed_models: [', 'allowed_models: [trap-', 1), encoding='utf-8')
        fx.config.write_text(old_config, encoding='utf-8')


def check(binary):
    with SharedFixture() as fx, fx.public_peer():
        fx.configure(binary)
        exec_journey(fx)
        edit_journey(fx)
        web_journey(fx)
        assert not fx.scoped and not fx.public and not fx.replies
        assert list(fx.binary.parent.iterdir()) == [fx.binary]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: standalone scoped exec, explicit edit decision and two tool-free Web Responses turns without duplicate dispatch')
