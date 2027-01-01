#!/usr/bin/env python3
"""Run Blood rollback checks: python3 -B tests/chat/test_model_switch_rollback.py /absolute/term-llm."""

from contextlib import ExitStack
import errno
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from threading import Thread
import time


ROWS, COLS = 42, 120
TIMEOUT = 15
CHAT_PATH = '/v1/chat/completions'
FIRST = 'north:north-v1'
SECOND = 'south:south-v2'
PRIVATE_URL = 'fixture-private-endpoint'
PRIVATE_KEY = 'fixture-private-key'
PRIVATE_HEADER = 'fixture-private-header'
PRIVATE_BODY = 'fixture-private-response'
SGR = re.compile(rb'\x1b\[[0-9;]*m')
FOOTER = re.compile(rb'\x1b\[' + str(ROWS).encode() + rb';1H\x1b\[2K([^\x1b]*)(?=\x1b)')


class Server(ThreadingHTTPServer):
    daemon_threads = False

    @property
    def base(self):
        return f'http://127.0.0.1:{self.server_port}/v1'


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def reply(self, status, kind, payload):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.server.requests.append((self.path, None))
        self.reply(404, 'text/plain', PRIVATE_BODY.encode())

    def do_POST(self):
        try:
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if 0 < length <= 1024 * 1024 else None
        except ValueError:
            body = None
        index = len(self.server.requests)
        self.server.requests.append((self.path, body))
        if self.path != CHAT_PATH or index >= len(self.server.answers):
            self.reply(404, 'text/plain', PRIVATE_BODY.encode())
            return
        text = self.server.answers[index]
        chunks = [
            {'id': 'fixture', 'choices': [{'index': 0, 'delta': {'content': text}}]},
            {'id': 'fixture', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
        ]
        sse = ''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks)
        self.reply(200, 'text/event-stream', (sse + 'data: [DONE]\n\n').encode())


class Chat:
    def __init__(self, binary, cwd, env):
        args = [str(binary), 'chat', '--no-session', '--tools', 'none', '--skills', 'none', '-p', FIRST]
        self.raw = bytearray()
        self.reaped = False
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                size = struct.pack('HHHH', ROWS, COLS, 0, 0)
                fcntl.ioctl(0, termios.TIOCSWINSZ, size)
                os.chdir(cwd)
                os.execve(binary, args, env)
            finally:
                os._exit(127)

    def close(self):
        try:
            if not self.reaped:
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)

    def read(self, timeout):
        if not select.select([self.fd], [], [], timeout)[0]:
            return False
        try:
            data = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            data = b''
        self.raw.extend(data)
        return bool(data)

    def send(self, text):
        start = len(self.raw)
        # Treat the text as a single composer insertion, then submit in the PTY.
        data = memoryview(b'\x1b[200~' + text.encode() + b'\x1b[201~\r')
        while data:
            data = data[os.write(self.fd, data):]
        return start

    def expect(self, start, footer_pattern, answer=None):
        deadline = time.monotonic() + TIMEOUT
        while True:
            data = SGR.sub(b'', self.raw[start:])
            footers = FOOTER.findall(data)
            if footers:
                footer = footers[-1].decode('utf-8', 'replace')
                idle = not re.search(r'\b(?:Thinking|Responding)\b', footer)
                if idle and re.search(footer_pattern, footer, re.I) and (answer is None or answer.encode() in data):
                    return footer
            left = deadline - time.monotonic()
            if left <= 0 or not self.read(left):
                raise AssertionError((footer_pattern, answer, data[-3000:]))

    def quit(self):
        self.send('/quit')
        deadline = time.monotonic() + TIMEOUT
        eof = False
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.reaped = True
                # Keep any final diagnostics written before the exit.
                while self.read(0):
                    pass
                assert os.waitstatus_to_exitcode(status) == 0, status
                return
            if eof:
                select.select([], [], [], .02)
            elif select.select([self.fd], [], [], .02)[0]:
                eof = not self.read(0)
        raise AssertionError('chat did not exit after /quit')


def launch_server(cleanup, answers=()):
    server = cleanup.enter_context(Server(('127.0.0.1', 0), Handler))
    server.requests, server.answers = [], answers
    return server


def start_server(cleanup, server):
    thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    cleanup.callback(thread.join)
    cleanup.callback(server.shutdown)


def check(binary):
    with tempfile.TemporaryDirectory(prefix='blood-rollback-') as directory, ExitStack() as cleanup:
        root = Path(directory)
        north = launch_server(cleanup, ('North baseline.', 'North after unknown.', 'North after disabled.',
                                        'North after malformed.', 'North after denied model.', 'North after bad URL.'))
        south = launch_server(cleanup, ('South baseline.', 'South after bad headers.', 'South after bad URL.'))
        trap = launch_server(cleanup)
        config = root / 'config' / 'term-llm'
        config.mkdir(parents=True)
        for name in ('home', 'data', 'state', 'cache', 'tmp'):
            (root / name).mkdir()
        entries = {
            'north': (north.base, 'north-v1', []),
            'south': (south.base, 'south-v2', []),
            'asleep': (trap.base, 'trap-model', ['enabled: false']),
            'restricted': (trap.base, 'admitted', ['allowed_models: [admitted]']),
            'bad-endpoint': (f'{trap.base}?{PRIVATE_URL}', 'trap-model', [f'api_key: {PRIVATE_KEY}']),
            # A managed header is syntactically valid YAML/policy, but rejected by native header construction.
            'bad-headers': (trap.base, 'trap-model', [f'headers: {{Host: {PRIVATE_HEADER}}}']),
        }
        lines = ['default_provider: north', 'provider_discovery: config', 'providers:']
        for name, (base, model, extra) in entries.items():
            lines += [f'  {name}:']
            lines += ['    ' + item for item in ('type: openai_compatible', f'model: {model}',
                                                 f'base_url: "{base}"', *extra)]
        (config / 'config.yaml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', LC_ALL='C.UTF-8', NO_COLOR='1',
                   HOME=str(root / 'home'), XDG_CONFIG_HOME=str(config.parent),
                   XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
                   XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root / 'tmp'),
                   TERM_LLM_SKIP_UPDATE_CHECK='1')

        # Fork the child before starting server threads; only the loopback sockets exist at this point.
        tty = Chat(binary, root, env)
        cleanup.callback(tty.close)
        for server in (north, south, trap):
            start_server(cleanup, server)
        conversation = []
        expected_counts = {north: 0, south: 0, trap: 0}

        def counts():
            assert {server: len(server.requests) for server in expected_counts} == expected_counts, (
                len(north.requests), len(south.requests), len(trap.requests), list(expected_counts.values()))

        def turn(server, route, prompt):
            model = route.split(':', 1)[1]
            reply = server.answers[expected_counts[server]]
            tty.expect(tty.send(prompt), '^' + re.escape(model) + r'\b', reply)
            expected_counts[server] += 1
            counts()
            path, payload = server.requests[-1]
            assert path == CHAT_PATH and payload['model'] == model, (path, payload)
            conversation.append(('user', prompt))
            actual = [(entry['role'], entry['content']) for entry in payload['messages'] if entry['role'] != 'system']
            assert actual == conversation, (actual, conversation)
            conversation.append(('assistant', reply))

        def reject(selector, reason, server, route, prompt):
            footer = tty.expect(tty.send('/model ' + selector), reason)
            assert selector not in footer, 'rejection echoed the raw selector'
            assert not footer.startswith('Switched model'), footer
            counts()
            # Go commands_model.go cmdModel opens a picker for bare /model;
            # verify the unchanged identity inside it, then dismiss before sending.
            tty.expect(tty.send('/model'), 'Enter switch', 'Current model: ' + route)
            os.write(tty.fd, b'\x1b')
            tty.expect(len(tty.raw), '^' + re.escape(route.split(':', 1)[1]) + r'\b')
            turn(server, route, prompt)

        tty.expect(0, r'^north-v1\b')
        turn(north, FIRST, 'Remember the alder.')
        reject('ghost:trap-model', r'(?:unknown|unsupported) provider|provider.*not configured',
               north, FIRST, 'Continue after unknown.')
        reject('asleep:trap-model', r'disabled', north, FIRST, 'Continue after disabled.')
        reject('north:bad?marker', r'invalid|usage', north, FIRST, 'Continue after malformed.')
        reject('restricted:not-admitted', r'allowed_models|not permitted|not allowed', north, FIRST, 'Continue after policy denial.')
        reject('bad-endpoint:trap-model', r'endpoint|url', north, FIRST, 'Continue after invalid endpoint.')

        tty.expect(tty.send('/model ' + SECOND), '^Switched model to ' + re.escape(SECOND) + '$')
        counts()
        turn(south, SECOND, 'Continue on the new host.')
        reject('bad-headers:trap-model', r'headers|credentials|policy', south, SECOND, 'Continue after invalid headers.')
        reject('bad-endpoint:trap-model', r'endpoint|url', south, SECOND, 'Continue after the second invalid endpoint.')
        tty.quit()
        counts()
        for marker in (PRIVATE_URL, PRIVATE_KEY, PRIVATE_HEADER, PRIVATE_BODY, trap.base):
            assert marker.encode() not in tty.raw, 'private fixture material escaped into terminal output'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: rejected PTY model switches preserve the active native host, model, and conversation')
