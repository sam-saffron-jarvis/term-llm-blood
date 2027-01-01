#!/usr/bin/env python3
"""A live native foreground switch must not move or bypass the auto reviewer."""

from contextlib import ExitStack, contextmanager
import errno
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import sys
import tempfile
import termios
import threading
import time


ROWS, COLS = 30, 120
CHAT = '/v1/chat/completions'
CSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
FOOTER = f'\x1b[{ROWS};1H\x1b[2K'.encode()
FIRST_PROMPT = 'Remember the fixture marker tangerine.'
FIRST_REPLY = 'First route is ready.'
PROPOSAL_PROMPT = 'Do not create a file. This is a synthetic denial check.'
FINAL_REPLY = 'Denial receipt confirmed.'
CALL_ID = 'call_guardian'
ARGS = {'path': 'must-not-exist.txt', 'content': 'synthetic-write'}
VERDICT = dict(outcome='deny', risk_level='high', user_authorization='unknown',
               rationale='Fixture denial, not authorization.')
START, END = '>>> APPROVAL REQUEST START', '>>> APPROVAL REQUEST END'
ROUTES = {
    'first-route': ('primary-model', 'synthetic-first-token'),
    'second-route': ('switch-model', 'synthetic-second-token'),
    'ollama': ('reviewer-model', 'synthetic-review-token'),
}


def sse(delta, reason='stop'):
    frames = ({'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
              {'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}]})
    return b''.join(b'data: ' + json.dumps(frame).encode() + b'\n\n' for frame in frames) + b'data: [DONE]\n\n'


class Peers:
    def __init__(self, target):
        self.target = target
        self.lock = threading.Lock()
        self.requests = []
        self.errors = []
        self.steps = [
            ('first-route', sse({'content': FIRST_REPLY})),
            ('second-route', sse({'tool_calls': [{
                'index': 0, 'id': CALL_ID, 'type': 'function',
                'function': {'name': 'write_file', 'arguments': json.dumps(ARGS)},
            }]}, 'tool_calls')),
            ('ollama', sse({'content': json.dumps(VERDICT)})),
            ('second-route', sse({'content': FINAL_REPLY})),
        ]

    def server(self, provider):
        peers = self
        model, token = ROUTES[provider]

        class Handler(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def reply(self, kind, body):
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path != '/v1/models':
                    self.send_error(404)
                    return
                self.reply('application/json', json.dumps({'data': [{'id': model}]}).encode())

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 1024 * 1024:
                        raise ValueError('invalid body size')
                    body = json.loads(self.rfile.read(size))
                except (ValueError, TimeoutError):
                    self.send_error(400)
                    return
                with peers.lock:
                    index = len(peers.requests)
                    peers.requests.append((provider, body, os.path.lexists(peers.target)))
                    expected = peers.steps[index:index + 1]
                    if self.path != CHAT or self.headers.get_all('Authorization') != [f'Bearer {token}']:
                        peers.errors.append(f'{provider}: wrong inference path or credential')
                        packet = None
                    elif not isinstance(body, dict) or body.get('model') != model:
                        peers.errors.append(f'{provider}: wrong inference model')
                        packet = None
                    elif not expected or expected[0][0] != provider:
                        peers.errors.append(f'{provider}: unexpected inference at step {index}')
                        packet = None
                    else:
                        packet = expected[0][1]
                if packet is None:
                    self.send_error(409)
                    return
                self.reply('text/event-stream', packet)

        return HTTPServer(('127.0.0.1', 0), Handler)


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        thread.join()


class Chat:
    def __init__(self, argv, env, cwd):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', ROWS, COLS, 0, 0))
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self.output = bytearray()
        self.status = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self.status is None:
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                _, self.status = os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)

    def read(self, deadline):
        if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
            return False
        try:
            chunk = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return False
        self.output.extend(chunk)
        return bool(chunk)

    def send(self, text):
        self.output.clear()
        data = (text + '\r').encode()
        assert os.write(self.fd, data) == len(data), 'PTY input truncated'

    def expect(self, text, *, idle_model=None, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            visible = CSI.sub(b'', self.output)
            footer = CSI.sub(b'', self.output.rsplit(FOOTER, 1)[-1]) if FOOTER in self.output else b''
            ready = idle_model is None or (
                idle_model.encode() in footer and b'Thinking' not in footer and b'Responding' not in footer
            )
            if (text.encode() in visible and ready
                    and not termios.tcgetattr(self.fd)[3] & termios.ECHO):
                return
            if time.monotonic() >= deadline or not self.read(deadline):
                raise AssertionError(f'chat did not show {text!r} at the expected stage')

    def quit(self):
        self.send('/quit')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                assert os.waitstatus_to_exitcode(status) == 0, 'chat did not exit cleanly'
                return
            self.read(min(deadline, time.monotonic() + 0.05))
        raise AssertionError('chat did not exit after /quit')


def check(binary):
    with tempfile.TemporaryDirectory(prefix='guardian-') as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        work = root / 'work'
        work.mkdir()
        target = work / ARGS['path']
        peers = Peers(target)
        servers = {name: stack.enter_context(peers.server(name)) for name in ROUTES}
        env = dict(PATH=str(root), HOME=str(root / 'home'), TMPDIR=str(root / 'tmp'),
                   TERM='xterm-256color', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for name in ('CONFIG_HOME', 'DATA_HOME', 'CACHE_HOME', 'STATE_HOME', 'RUNTIME_DIR'):
            env[f'XDG_{name}'] = str(root / name.lower())
        for key in ('HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            Path(env[key]).mkdir(mode=0o700)
        config_dir = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
        config_dir.mkdir(mode=0o700)
        config = 'default_provider: first-route\nproviders:\n'
        for name, (model, token) in ROUTES.items():
            url = f'http://127.0.0.1:{servers[name].server_port}/v1'
            config += (f'  {name}:\n    type: openai_compatible\n'
                       f'    model: {model}\n    base_url: {url}\n    api_key: {token}\n')
        config += 'guardian:\n  provider: ollama\n  model: reviewer-model\n  timeout_seconds: 5\n'
        (config_dir / 'config.yaml').write_text(config, encoding='utf-8')
        argv = [str(binary), 'chat', '--no-session', '--skills', 'none',
                '--tools', 'write_file', '--approval', 'auto']

        # Fork the PTY before starting server threads. Each socket is already bound.
        chat = stack.enter_context(Chat(argv, env, work))
        for server in servers.values():
            stack.enter_context(serving(server))
        chat.expect('Type a message', idle_model=ROUTES['first-route'][0])
        chat.send(FIRST_PROMPT)
        chat.expect(FIRST_REPLY, idle_model=ROUTES['first-route'][0])
        chat.send('/model second-route:switch-model')
        chat.expect('Switched model to second-route:switch-model')
        chat.send(PROPOSAL_PROMPT)
        chat.expect(FINAL_REPLY, idle_model=ROUTES['second-route'][0])
        chat.quit()

        with peers.lock:
            assert not peers.errors, peers.errors
            assert [who for who, _, _ in peers.requests] == [who for who, _ in peers.steps]
            assert not any(existed for _, _, existed in peers.requests), 'write ran before the turn finished'
            _, proposed, reviewed, follow = [body for _, body, _ in peers.requests]
        assert not os.path.lexists(target), 'denied write created a target'
        assert any(tool['function']['name'] == 'write_file' for tool in proposed['tools'])
        assert not reviewed.get('tools'), 'reviewer received foreground tool definitions'
        evidence, = [msg['content'] for msg in reviewed['messages'] if msg['role'] == 'user']
        assert PROPOSAL_PROMPT in evidence and START in evidence and END in evidence
        section = evidence.split(START, 1)[1].split(END, 1)[0]
        _, instruction, action_json = section.split('\n', 2)
        assert instruction.startswith('Assess the exact planned local file action')
        action = json.loads(action_json)
        assert action == dict(type='file', tool='write_file', operation='write',
                              scope='file', path=str(target)), action
        receipt, = [msg for msg in follow['messages'] if msg['role'] == 'tool']
        assert receipt['tool_call_id'] == CALL_ID
        denial = 'Error [PERMISSION_DENIED]: guardian denied this action: ' + VERDICT['rationale']
        assert receipt['content'].startswith(denial), ('B did not get the explicit Guardian denial', receipt)
        for who, body, _ in peers.requests:
            if who != 'ollama':
                for message in body['messages']:
                    wire = json.dumps(message)
                    assert START not in wire and END not in wire
                    if body is not follow or message is not receipt:
                        assert VERDICT['rationale'] not in wire


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: after the foreground switch, only Guardian reviewed the write, and B received its denial')


if __name__ == '__main__':
    main()
