"""Loopback-only provider and PTY fixture for the native edit command."""
import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import tempfile
import termios
import threading
import time
from contextlib import contextmanager

import ask_driver
from chatgpt_driver import DISCOVERY_PATH, PREFIX, sse_chunks


class EditPty:
    def __init__(self, argv, root, env, rows, cols):
        self.fd, slave = pty.openpty()
        self.output = bytearray()
        self.offset = 0
        try:
            self.resize(rows, cols)
            self.proc = subprocess.Popen(argv, cwd=root, env=env, stdin=slave,
                                         stdout=slave, stderr=slave, start_new_session=True)
        except BaseException:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)

    def resize(self, rows, cols):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def send(self, data):
        os.write(self.fd, data)

    def read(self, wait):
        if not select.select([self.fd], [], [], wait)[0]:
            return False
        try:
            data = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return False
        self.output.extend(data)
        return bool(data)

    def expect(self, text, timeout=5):
        deadline = time.monotonic() + timeout
        while True:
            visible = re.sub(rb'\x1b\[[0-?]*[ -/]*[@-~]', b'', self.output).replace(b'\r', b'')
            index = visible.find(text.encode(), self.offset)
            if index >= 0:
                self.offset = index + len(text.encode())
                return
            left = deadline - time.monotonic()
            if left <= 0 or (not self.read(min(.05, left)) and self.proc.poll() is not None):
                raise AssertionError((text, bytes(self.output[-1200:])))

    def finish(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(('PTY timeout', bytes(self.output[-1200:])))
            self.read(min(.05, left))
        while self.read(0):
            pass
        return self.proc.returncode, bytes(self.output)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=5)
        os.close(self.fd)


class EditFixture:
    def __init__(self, exe, transport='ollama', reply=None, *, mode='ok'):
        assert transport in ('ollama', 'chatgpt')
        assert mode in ('ok', 'stall', 'truncated', 'http_error', 'tool_call', 'refusal')
        self.exe = Path(exe).resolve(strict=True)
        self.transport = transport
        self.reply = '' if reply is None else reply
        self.mode = mode
        self.requests = []
        self.started = threading.Event()
        self.release = threading.Event()

    def packets(self, text):
        midpoint = len(text) // 2
        pieces = [part for part in (text[:midpoint], text[midpoint:]) if part]
        if self.transport == 'ollama':
            packets = [ask_driver.encode(part) for part in pieces]
            finish = 'stop'
            if self.mode == 'tool_call':
                packets.append(ask_driver.encode(ask_driver.tool()))
                finish = 'tool_calls'
            if self.mode == 'refusal':
                packets.append(ask_driver.encode({'choices': [{'index': 0, 'delta': {'refusal': 'hidden-refusal'}, 'finish_reason': None}]}))
            if self.mode != 'truncated':
                packets.extend((ask_driver.encode({'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]}), b'data: [DONE]\n\n'))
            return packets
        events = [{'type': 'response.output_text.delta', 'delta': part} for part in pieces]
        output = []
        if self.mode == 'tool_call':
            item = {'id': 'fc_fixture', 'type': 'function_call', 'call_id': 'call_fixture',
                    'name': 'read_file', 'arguments': '{"path":"never.txt"}', 'status': 'completed'}
            events.append({'type': 'response.output_item.done', 'item': item, 'output_index': 0})
            output.append(item)
        if self.mode == 'refusal':
            events.append({'type': 'response.refusal.delta', 'delta': 'hidden-refusal'})
        if self.mode != 'truncated':
            events.append({'type': 'response.completed', 'response': {
                'id': 'resp_fixture', 'status': 'completed', 'output': output,
                'usage': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 5},
            }})
        return sse_chunks(events)

    def __enter__(self):
        fixture = self
        delegated = self.transport == 'chatgpt'
        token = 'fake-edit-test-only'

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, packets, kind='application/json'):
                try:
                    self.send_response(status)
                    if status == 429:  # Beyond the retry window, so final at once.
                        self.send_header('Retry-After', '3600')
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(sum(map(len, packets))))
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(packet)
                        self.wfile.flush()
                except ConnectionError:
                    pass  # Cancellation can close the client mid-response.

            def authorized(self):
                return self.headers.get_all('Authorization') == [f'Bearer {token}']

            def do_GET(self):
                if not (delegated and self.path == DISCOVERY_PATH and self.authorized()):
                    return self.reply(404, [b'{}'])
                discovery = {'revision': 1, 'providers': [{'id': 'chatgpt', 'family': 'inference',
                             'routes': [{'name': 'chatgpt', 'profile': 'chatgpt', 'local_prefix': PREFIX}]}]}
                self.reply(200, [json.dumps(discovery).encode()])

            def do_POST(self):
                if delegated:
                    if self.path != PREFIX + 'responses' or not self.authorized():
                        return self.reply(404, [b'{}'])
                elif self.path != '/v1/chat/completions':
                    return self.reply(404, [b'{}'])
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fixture.requests.append(body)
                fixture.started.set()
                if fixture.mode == 'stall':
                    fixture.release.wait(10)
                    return
                if fixture.mode == 'http_error':
                    return self.reply(429, [b'{"error":{"message":"hidden-provider-error"}}'])
                text = fixture.reply(body) if callable(fixture.reply) else fixture.reply
                self.reply(200, fixture.packets(text), 'text/event-stream')

        self.tmp = tempfile.TemporaryDirectory(prefix='blood-edit-')
        base = Path(self.tmp.name)
        self.root, home, xdg = (base / name for name in ('workspace', 'home', 'xdg'))
        for directory in (self.root, home, xdg):
            directory.mkdir(mode=0o700)
        self.config = xdg / 'fixture.yaml'
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        url = f'http://127.0.0.1:{self.server.server_port}'
        self.config.write_text(f'''default_provider: {self.transport}
providers:
  ollama:
    type: openai_compatible
    model: edit-fixture
    base_url: {url}/v1
  chatgpt:
    type: chatgpt
    model: gpt-6.2-sol-medium
proxy:
  url: {url}
  token: {token}
  providers: [chatgpt]
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.env = dict(HOME=str(home), XDG_CONFIG_HOME=str(xdg), XDG_DATA_HOME=str(xdg),
                        XDG_STATE_HOME=str(xdg), XDG_CACHE_HOME=str(xdg), LC_ALL='C.UTF-8',
                        PATH='/usr/bin:/bin', TERM='xterm-256color')
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,))
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.release.set()
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.tmp.cleanup()

    def argv(self, args):
        return [self.exe, '--config', self.config, *map(str, args)]

    def run(self, *args, input=b'', timeout=5):
        return subprocess.run(self.argv(args), cwd=self.root, env=self.env,
                              input=input, capture_output=True, timeout=timeout)

    @contextmanager
    def pty(self, *args, rows=40, cols=110):
        session = EditPty(self.argv(args), self.root, self.env, rows, cols)
        try:
            yield session
        finally:
            session.close()
