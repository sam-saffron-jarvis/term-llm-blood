"""Disposable real chat PTYs and loopback-only provider adapters for Wave 08."""

import codecs
from contextlib import contextmanager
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
import termios
import threading
import time
import unicodedata

from chat_driver import _turn_packets


class Screen:
    """Small terminal emulator for the cursor/erase operations these TUIs use."""
    csi = re.compile(r'\x1b\[([0-?]*)([ -/]*)([@-~])')

    def __init__(self, rows, cols):
        self.pending = ''
        self.saved = (0, 0)
        self.resize(rows, cols)

    def resize(self, rows, cols):
        self.rows, self.cols = rows, cols
        self.clear()

    def clear(self):
        self.y = self.x = 0
        self.cells = [[' '] * self.cols for _ in range(self.rows)]

    def newline(self):
        if self.y == self.rows - 1:
            self.cells.pop(0)
            self.cells.append([' '] * self.cols)
        else:
            self.y += 1

    def control(self, params, op):
        if params.startswith(('?', '>', '<', '=')):
            if op == 'h' and params in ('?1049', '?1047'):
                self.clear()
            return
        values = params.split(';')
        n = int(values[0]) if values[0].isdigit() else 0
        step = n or 1
        if op in 'Hf':
            self.y = step - 1
            self.x = (int(values[1] or '1') or 1) - 1 if len(values) > 1 else 0
        elif op in 'ABEF':
            self.y += -step if op in 'AF' else step
            if op in 'EF':
                self.x = 0
        elif op in 'CD':
            self.x += step if op == 'C' else -step
        elif op == 'G':
            self.x = step - 1
        elif op == 'd':
            self.y = step - 1
        elif op in 'JK':
            for y, row in enumerate(self.cells):
                if op == 'K' and y != self.y:
                    continue
                if n == 2 or (op == 'J' and ((n == 0 and y > self.y) or (n == 1 and y < self.y))):
                    row[:] = [' '] * self.cols
                elif y == self.y and n in (0, 1):
                    lo, hi = (self.x, self.cols) if n == 0 else (0, min(self.cols, self.x + 1))
                    row[lo:hi] = [' '] * (hi - lo)
        elif op in 'XP@':
            row = self.cells[self.y]
            count = min(step, self.cols - self.x)
            if op == 'X':
                row[self.x:self.x + count] = [' '] * count
            elif op == 'P':
                row[self.x:] = row[self.x + count:] + [' '] * count
            else:
                row[self.x:] = [' '] * count + row[self.x:self.cols - count]
        elif op == 's':
            self.saved = self.y, self.x
        elif op == 'u' and not params:
            self.y, self.x = self.saved
        self.y = max(0, min(self.y, self.rows - 1))
        self.x = max(0, min(self.x, self.cols - 1))

    def feed(self, text):
        data = self.pending + text
        i = 0
        while i < len(data):
            c = data[i]
            if c == '\x1b':
                if i + 1 == len(data):
                    break
                kind = data[i + 1]
                if kind == '[':
                    match = self.csi.match(data, i)
                    if not match:
                        break
                    self.control(match[1], match[3])
                    i = match.end()
                    continue
                if kind in ']P_^X':
                    end = re.search(r'\x07|\x1b\\', data[i + 2:])
                    if not end:
                        break
                    i += 2 + end.end()
                    continue
                if kind in '()':
                    if i + 2 == len(data):
                        break
                    i += 3
                    continue
                if kind == '7':
                    self.saved = self.y, self.x
                elif kind == '8':
                    self.y, self.x = self.saved
                i += 2
                continue
            if c == '\r':
                self.x = 0
            elif c == '\n':
                self.newline()
            elif c == '\b':
                self.x = max(0, self.x - 1)
            elif c == '\t':
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif c.isprintable():
                if unicodedata.combining(c):
                    if self.x:
                        self.cells[self.y][self.x - 1] += c
                else:
                    width = 2 if unicodedata.east_asian_width(c) in 'WF' else 1
                    if self.x + width > self.cols:
                        self.x = 0
                        self.newline()
                    self.cells[self.y][self.x] = c
                    if width == 2:
                        self.cells[self.y][self.x + 1] = ''
                    self.x += width
            i += 1
        self.pending = data[i:]

    def text(self):
        return '\n'.join(''.join(line).rstrip() for line in self.cells)


class Terminal:
    def __init__(self, binary, argv, env, cwd, rows, cols):
        self.painted = False
        self.frame = Screen(rows, cols)
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.code = None
        self.eof = False
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                self.set_size(0, rows, cols)
                os.chdir(cwd)
                os.execve(binary, argv, env)
            finally:
                os._exit(127)

    @staticmethod
    def set_size(fd, rows, cols):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def resize(self, rows, cols):
        self.frame.resize(rows, cols)
        self.set_size(self.fd, rows, cols)

    def send(self, data):
        self.painted = False
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view):]

    def read(self, timeout):
        if not self.eof and select.select([self.fd], [], [], timeout)[0]:
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            self.eof = not data
            if f'\x1b[{self.frame.rows};1H\x1b[2K'.encode() in data:
                self.painted = True
            self.frame.feed(self.decoder.decode(data, final=self.eof))
            return bool(data)
        if self.eof and timeout:
            time.sleep(timeout)
        return False

    def screen(self):
        while self.read(0):
            pass
        return self.frame.text()

    def expect_idle(self, timeout=8):
        # Require a post-input footer repaint, not the idle screen before send.
        deadline = time.monotonic() + timeout
        while True:
            screen = self.screen()
            status = screen.split('\n')[-1].strip()
            left = deadline - time.monotonic()
            if (self.painted and status and not re.search(r'\b(?:Thinking|Responding)\b', status)
                    and not self.read(min(max(left, 0), .04))):
                if not self.eof and not termios.tcgetattr(self.fd)[3] & termios.ECHO:
                    return status
            if left <= 0 or self.eof:
                raise AssertionError(('idle footer', screen))
            self.read(min(left,.02))

    def expect(self, text, timeout=8):
        deadline = time.monotonic() + timeout
        while True:
            screen = self.screen()
            left = deadline - time.monotonic()
            if text in screen and not self.read(min(max(left, 0), .04)):
                if self.eof or not termios.tcgetattr(self.fd)[3] & termios.ECHO:
                    return
            if left <= 0 or self.eof:
                raise AssertionError((text, self.frame.text()))
            self.read(min(left, .04))

    def finish(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            if time.monotonic() >= deadline:
                raise AssertionError(('chat did not exit', self.screen()))
            self.read(.02)
        assert self.code == 0, (self.code, self.screen())

    def close(self):
        try:
            if self.code is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    try:
                        os.kill(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)


class OfflineChat:
    def __init__(self, binary, root, variant='blood', *, rows=24, cols=80):
        assert variant in ('blood', 'go')
        self.binary, self.variant = Path(binary).resolve(strict=True), variant
        self.home = root / 'home'
        self.cwd = root / 'workspace'
        self.db = self.cwd / 'sessions.db'
        self.rows, self.cols = rows, cols
        self.cv = threading.Condition()
        self.plans, self.requests = [], []
        self.stop = threading.Event()

    def __enter__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 3
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def response(self, body):
                packet = json.dumps(body).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(packet)))
                self.end_headers()
                self.wfile.write(packet)

            def do_GET(self):
                if self.path == '/api/tags':
                    self.response({'models': [{'name': 'fixture:latest', 'model': 'fixture:latest'}]})
                elif self.path == '/api/version':
                    self.response({'version': '0.14.0'})
                elif self.path == '/v1/models':
                    self.response({'data': [{'id': 'fixture:latest'}]})
                else:
                    self.send_error(404)

            def do_POST(self):
                try:
                    n = int(self.headers['Content-Length'])
                    if not 0 < n <= 1024 * 1024:
                        raise ValueError('invalid length')
                    body = json.loads(self.rfile.read(n))
                except (KeyError, TypeError, ValueError):
                    self.send_error(400)
                    return
                if self.path == '/api/show':
                    self.response({'capabilities': ['completion'], 'model_info': {'llama.context_length': 32768}})
                    return
                is_go = owner.variant == 'go'
                if self.path != ('/api/chat' if is_go else '/v1/chat/completions'):
                    self.send_error(404)
                    return
                with owner.cv:
                    index = len(owner.requests)
                    owner.requests.append(body)
                    plan = owner.plans[index] if index < len(owner.plans) else None
                    owner.cv.notify_all()
                if plan is None:
                    self.send_error(409, 'Unscripted inference')
                    return
                kind, payload = plan
                if is_go:
                    assert kind != 'tool'
                    first = {'model': 'fixture:latest', 'message': {'role': 'assistant', 'content': payload}, 'done': False}
                    last = {'model': 'fixture:latest', 'message': {'role': 'assistant', 'content': ''},
                            'done': True, 'done_reason': 'stop', 'prompt_eval_count': 10, 'eval_count': 4}
                    packets = [(json.dumps(chunk) + '\n').encode() for chunk in (first, last)]
                elif kind == 'tool':
                    name, args = payload
                    packets = _turn_packets({'calls': [(f'call-{index}', name, args)]})
                else:
                    packets = _turn_packets([payload])
                self.close_connection = True
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/x-ndjson' if is_go else 'text/event-stream')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    for packet in packets[:1] if kind == 'stall' else packets:
                        self.wfile.write(f'{len(packet):x}\r\n'.encode() + packet + b'\r\n')
                        self.wfile.flush()
                    if kind == 'stall':
                        owner.stop.wait(30)
                    else:
                        self.wfile.write(b'0\r\n\r\n')
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

        self.cwd.mkdir(parents=True)
        config = self.home / 'config' / 'term-llm'
        config.mkdir(parents=True)
        class Server(ThreadingHTTPServer):
            daemon_threads = False

        self.server = Server(('127.0.0.1', 0), Handler)
        url = f'http://127.0.0.1:{self.server.server_port}'
        go = self.variant == 'go'
        try:
            (config / 'config.yaml').write_text(
                'default_provider: ollama\nproviders:\n  ollama:\n'
                f'    type: {"ollama" if go else "openai_compatible"}\n'
                f'    model: fixture:latest\n    base_url: {url if go else url + "/v1"}\n'
                'sessions:\n  enabled: true\n', encoding='utf-8')
            self.env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', NO_COLOR='1', LC_ALL='C.UTF-8',
                            SHELL='/bin/sh', HOME=str(self.home), XDG_CONFIG_HOME=str(config.parent),
                            XDG_DATA_HOME=str(self.home / 'data'), XDG_STATE_HOME=str(self.home / 'state'),
                            XDG_CACHE_HOME=str(self.home / 'cache'), TERM_LLM_SKIP_UPDATE_CHECK='1',
                            OLLAMA_HOST=url)
            self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
            self.thread.start()
        except BaseException:
            self.server.server_close()
            raise
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        assert not self.thread.is_alive(), 'fixture server did not stop'

    def _queue(self, kind, payload):
        with self.cv:
            self.plans.append((kind, payload))

    def reply(self, text):
        self._queue('reply', text)

    def tool(self, name, args):
        self._queue('tool', (name, args))

    def stall(self, partial):
        self._queue('stall', partial)

    def wait_request(self, index, timeout=8):
        with self.cv:
            if not self.cv.wait_for(lambda: len(self.requests) > index, timeout):
                raise TimeoutError(f'inference {index} did not arrive')
            return self.requests[index]

    @contextmanager
    def launch(self, *chat_args):
        argv = [str(self.binary), 'chat', '--session-db', str(self.db), *chat_args]
        tty = Terminal(self.binary, argv, self.env, self.cwd, self.rows, self.cols)
        try:
            yield tty
            tty.finish()
        finally:
            tty.close()
