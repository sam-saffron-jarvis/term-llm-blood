#!/usr/bin/env python3
"""Standalone Zen on existing exec, edit and ordinary Web Responses paths."""

from contextlib import closing, contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

# Use the existing real PTY driver and the historical single-file edit protocol.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from n03_edit_fixture import EditPty
from test_a11_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from web_chat_fixture import payload


MODEL = 'deepseek-v4-flash'
PROVIDER = 'zen:' + MODEL
KEY = 'synthetic-b8c-shared-key'
WEB_TOKEN = 'synthetic-b8c-private-web-token'
ROOT = '/custom/shared/zen'
COMMAND = 'printf fixture > must-not-run'


def sse(content=None, *, name='', arguments=None):
    if name:
        delta = {'tool_calls': [{'index': 0, 'id': 'call_fixture', 'type': 'function',
                                 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}
    else:
        delta = {'role': 'assistant', 'content': content}
    frames = [(delta, None), ({}, 'tool_calls' if name else 'stop')]
    return b''.join(b'data: ' + json.dumps({
        'object': 'chat.completion.chunk', 'model': MODEL,
        'choices': [{'index': 0, 'delta': part, 'finish_reason': finish}],
    }).encode() + b'\n\n' for part, finish in frames) + b'data: [DONE]\n\n'


class Peer(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def respond(self):
        n = int(self.headers.get('Content-Length', '0'))
        data = self.rfile.read(n) if 0 < n <= 1024 * 1024 else b''
        ok = (self.command == 'POST' and self.path == ROOT + '/chat/completions'
              and self.headers.get_all('Authorization') == ['Bearer ' + KEY]
              and self.headers.get_content_type() == 'application/json'
              and KEY.encode() not in data and WEB_TOKEN.encode() not in data)
        self.server.calls.append((ok, data))
        reply, self.server.reply = self.server.reply, None
        if not ok or not reply:
            self.send_error(409)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    do_POST = do_GET = do_CONNECT = respond


class Fixture:
    def __init__(self, root, source, peer):
        self.peer = peer
        peer.calls, peer.reply = [], None
        self.env = dict(TERM='xterm-256color', NO_COLOR='1', LC_ALL='C.UTF-8',
                        TERM_LLM_SKIP_UPDATE_CHECK='1', TERM_LLM_SERVE_TOKEN=WEB_TOKEN)
        for key in ('HOME', 'TMPDIR', 'PATH', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_DATA_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)
        self.exe = Path(self.env['PATH']) / 'term-llm'
        shutil.copy2(source, self.exe)
        assert list(self.exe.parent.iterdir()) == [self.exe]
        self.cwd = root / 'workspace'
        self.cwd.mkdir(mode=0o700)
        origin = f'http://127.0.0.1:{peer.server_port}'
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = origin
        self.env['NO_PROXY'] = self.env['no_proxy'] = '127.0.0.1'
        config = Path(self.env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    api_key: {KEY}
    base_url: {origin}{ROOT}
    model: {MODEL}
    allowed_models: [{MODEL}]
''', encoding='utf-8')
        config.chmod(0o600)
        self.config = config

    def run(self, *args):
        result = subprocess.run([self.exe, *args], cwd=self.cwd, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
        assert KEY.encode() not in result.stdout + result.stderr
        return result

    def take(self, expected_model=MODEL):
        assert len(self.peer.calls) == 1 and self.peer.reply is None, len(self.peer.calls)
        ok, data = self.peer.calls.pop()
        assert ok, 'unexpected provider operation or authentication'
        request = json.loads(data)
        assert request['model'] == expected_model and request['stream'] is True and 'input' not in request
        return request


def check_exec(f):
    prompt = 'Suggest a fixture marker command.'
    for args, reason in (([], b'non-interactive'), (['--auto-pick'], b'TERM_LLM_ALLOW_AUTORUN'),
                         (['--print-only', '-p', 'zen:blocked'], b'allowed_models')):
        r = f.run('exec', *args, prompt)
        assert r.returncode == 1 and reason in r.stderr and not r.stdout and not f.peer.calls
    f.peer.reply = sse(name='suggest_commands', arguments={'suggestions': [
        {'command': COMMAND, 'explanation': 'fixture preview only', 'likelihood': 9}]})
    r = f.run('exec', '--print-only', '-n', '1', '-p', PROVIDER, prompt)
    assert r.returncode == 0 and r.stdout == (COMMAND + '\n').encode(), r
    assert not list(f.cwd.iterdir()), 'print-only suggestion was executed'
    req = f.take()
    tool, = req['tools']
    assert tool['function']['name'] == 'suggest_commands' and prompt in req['messages'][-1]['content']
    assert req['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}


def check_edit(f):
    path = f.cwd / TARGET
    path.write_text(BEFORE, encoding='utf-8')
    path.chmod(0o640)
    old = path.stat()
    args = ['edit', '--no-session', '-p', PROVIDER, '-f', TARGET, REQUEST]

    def unchanged():
        assert path.read_text(encoding='utf-8') == BEFORE
        assert path.stat().st_ino == old.st_ino and path.stat().st_mtime_ns == old.st_mtime_ns
        assert list(f.cwd.iterdir()) == [path]

    def wire():
        req = f.take()
        assert not req.get('tools') and 'tool_choice' not in req
        system, user = req['messages']
        assert system['role'] == 'system' and user['role'] == 'user'
        body = json.loads(user['content'])
        assert body['target'] == TARGET and body['request'] == REQUEST and body['snapshot'] == BEFORE
        assert body['read_only_context'] == ''

    r = f.run(*args, '--tools=all')
    assert r.returncode == 1 and not f.peer.calls
    f.peer.reply = sse(name='read_file', arguments={'path': TARGET})
    r = f.run(*args, '--dry-run')
    assert r.returncode == 1 and b'unexpected tool call' in r.stderr and not r.stdout, r
    unchanged()
    wire()
    f.peer.reply = sse(PROPOSAL)
    r = f.run(*args, '--dry-run')
    assert r.returncode == 0 and r.stdout == EXPECTED_DIFF.encode() and not r.stderr, r
    unchanged()
    wire()
    for key, code in ((b'n', 2), (b'y', 0)):
        f.peer.reply = sse(PROPOSAL)
        with path.open('rb') as original, closing(EditPty([f.exe, *args], f.cwd, f.env, 30, 110)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            for line in EXPECTED_DIFF.splitlines():
                assert line.encode() in tty.output
            unchanged()
            wire()
            tty.send(key)
            status, output = tty.finish()
            assert status == code and KEY.encode() not in output and original.read() == BEFORE.encode()
        if key == b'n':
            unchanged()
    assert path.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')
    assert path.stat().st_ino != old.st_ino and path.stat().st_mode == old.st_mode
    assert list(f.cwd.iterdir()) == [path]


@contextmanager
def web(f, selector=PROVIDER):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    proc = subprocess.Popen([f.exe, 'serve', 'web', '--port', str(port), '-p', selector],
                            cwd=f.cwd, env=f.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            assert proc.poll() is None, 'web server quit at startup'
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.02)
        else:
            raise AssertionError('web startup timed out')
        yield port
    finally:
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate(timeout=3)
        assert KEY.encode() not in err and WEB_TOKEN.encode() not in err


def post(port, data, *, auth=True, sid='', path='responses'):
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = 'Bearer ' + WEB_TOKEN
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
        conn.request('POST', '/ui/v1/' + path, json.dumps(data).encode(), headers)
        response = conn.getresponse()
        body = response.read()
        assert KEY.encode() not in body and WEB_TOKEN.encode() not in body
        return response.status, response.headers, body


def check_web(f, port):
    assert post(port, payload('reject'), auth=False)[0] == 401
    for override in ({'provider': 'other'}, {'model': 'blocked'}, {'tools': []}, {'agent': 'other'}):
        assert post(port, {**payload('reject'), **override})[0] == 400
    # This separate stateless API remains restricted to a loopback Ollama route.
    assert post(port, {'messages': [{'role': 'user', 'content': 'reject'}]}, path='chat/completions')[0] == 503
    assert not f.peer.calls
    sid, history = '', []
    for prompt, answer in [('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')]:
        f.peer.reply = sse(answer)
        request = dict(payload(prompt), provider='zen', model=MODEL)
        status, headers, raw = post(port, request, sid=sid)
        assert status == 200 and headers.get_content_type() == 'text/event-stream'
        assert raw.endswith(b'data: [DONE]\n\n')
        events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b'data: {')]
        assert events[0]['type'] == 'response.created' and events[-1]['type'] == 'response.completed', (prompt, len(f.peer.calls), raw)
        assert ''.join(e['delta'] for e in events if e['type'] == 'response.output_text.delta') == answer
        assert headers['x-session-id'] and (not sid or headers['x-session-id'] == sid)
        sid = headers['x-session-id']
        history.append(('user', prompt))
        req = f.take()
        assert not req.get('tools') and 'tool_choice' not in req
        assert [(m['role'], m['content']) for m in req['messages'] if m['role'] != 'system'] == history
        history.append(('assistant', answer))
        if len(history) == 2:
            # Never replace the startup route with the current file between turns.
            config = f.config.read_text(encoding='utf-8')
            f.config.write_text(config.replace(ROOT, '/trap'), encoding='utf-8')
    f.config.write_text(config, encoding='utf-8')
    f.peer.reply = sse(name='read_file', arguments={'path': TARGET})
    status, _, raw = post(port, payload('Reject unsolicited tools.'), sid=sid)
    assert status == 200 and b'event: response.failed' in raw and b'response.completed' not in raw
    assert not f.take().get('tools') and b'status: reviewed' not in raw


def check_web_policy(f):
    # An inline Web selector has its own fixed identity. Both that identity
    # and the canonical model sent to the provider must be allowed.
    config = f.config.read_text(encoding='utf-8')
    for allowed in ('big_pickle', 'big-pickle', 'big_pickle, big-pickle'):
        f.config.write_text(config.replace(f'[{MODEL}]', f'[{allowed}]'), encoding='utf-8')
        with web(f, 'zen:big_pickle') as port:
            admitted = ',' in allowed
            f.peer.reply = sse('Normalized alias.') if admitted else None
            status, _, raw = post(port, dict(payload('Check Web alias.'), provider='zen', model='big_pickle'))
            assert status == 200
            if admitted:
                assert b'event: response.completed' in raw and b'Normalized alias.' in raw
                assert not f.take('big-pickle').get('tools')
            else:
                assert b'event: response.failed' in raw and not f.peer.calls


def check(source):
    with tempfile.TemporaryDirectory(prefix='b8c-shared-', dir='/tmp') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer:
        f = Fixture(Path(tmp), source, peer)
        worker = threading.Thread(target=peer.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            check_exec(f)
            check_edit(f)
            with web(f) as port:
                check_web(f, port)
            check_web_policy(f)
            assert not peer.calls and list(f.exe.parent.iterdir()) == [f.exe]
        finally:
            peer.shutdown()
            worker.join(timeout=3)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: standalone direct Zen print-only exec, reviewed edit, and authenticated Web Responses')
