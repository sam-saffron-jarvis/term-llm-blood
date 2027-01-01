"""Hermetic chat fixture: a real PTY and a timed, loopback-only SSE peer."""

import errno
import fcntl
import http.server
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

from ask_driver import encode, tool


# Strip terminal controls, treating absolute row positioning as a row boundary
# because chat paints rows with CUP rather than writing LF to the terminal.
_ESCAPE = re.compile(
    r'(?P<row>(?:\x1b\[|\x9b)[0-9;]*[Hf])'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*(?:[@-~]|$)'
    r'|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)'
    r'|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|$)'
    r'|\x1b[ -/]*(?:[0-~]|$)'
    r'|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)
_ALT_SCREEN = b'\x1b[?1049h'


def _visible(raw):
    return _ESCAPE.sub(lambda match: '\n' if match.group('row') else '',
                       raw.decode(errors='replace'))


def _turn_packets(turn):
    if isinstance(turn, dict):
        # Structured turns carry (id, name, arguments) triples, with optional text.
        parts = [turn['text']] if turn.get('text') else []
        calls = turn['calls']
        for index, (call_id, name, args) in enumerate(calls):
            arguments = json.dumps(args, ensure_ascii=False)
            split = len(arguments) // 2
            parts.append(tool(id=call_id, name=name, arguments=arguments[:split], index=index))
            continuation = {'index': index, 'function': {'arguments': arguments[split:]}}
            parts.append({'choices': [dict(index=0, delta={'tool_calls': [continuation]},
                                           finish_reason=None)]})
        packets = [encode(part) for part in parts]
        reason = 'tool_calls' if calls else 'stop'
    else:
        packets = [encode(part) for part in turn]
        if turn and isinstance(turn[-1], bytes):
            return packets
        reason = 'tool_calls' if any(b'"tool_calls"' in p for p in packets) else 'stop'
    packets.append(encode({'choices': [dict(index=0, delta={}, finish_reason=reason)]})
                   + b'data: [DONE]\n\n')
    return packets


class Chat:
    def __init__(self, args=(), turns=None, start=.08, gap=.06, cols=80, rows=24,
                 env=None, config_suffix='', files=None, cwd='.'):
        self._files, self._cwd = {} if files is None else files, cwd
        self._binary = Path(sys.argv[1]).resolve(strict=True)
        self._args = tuple(args)
        self._turns = [['Ready']] if turns is None else turns
        self._start, self._gap = start, gap
        self._size = cols, rows
        self._env, self._config_suffix = env, config_suffix
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._offset = 0
        self._eof = False
        self._tmp = self._server = self._thread = None
        self.pid = self.fd = self.code = None
        self.raw = b''
        self.requests = []

    def __enter__(self):
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            timeout = 2

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.close_connection = True
                if self.path != '/v1/chat/completions':
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers['Content-Length'])
                    if length < 0:
                        raise ValueError('negative length')
                    request = json.loads(self.rfile.read(length))
                except (TypeError, ValueError):
                    self.send_error(400)
                    return
                with owner._lock:
                    n = len(owner.requests)
                    owner.requests.append(request)
                if n >= len(owner._turns):
                    self.send_error(409)
                    return
                packets = _turn_packets(owner._turns[n])
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    for i, packet in enumerate(packets):
                        if owner._stop.wait(owner._gap if i else owner._start):
                            return
                        if packet:
                            self.wfile.write(f'{len(packet):x}\r\n'.encode() + packet + b'\r\n')
                            self.wfile.flush()
                    self.wfile.write(b'0\r\n\r\n')
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

        try:
            self._tmp = tempfile.TemporaryDirectory(prefix='chat-pty-')
            self.root = Path(self._tmp.name).resolve()
            self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            config = self.root / '.config' / 'term-llm'
            config.mkdir(parents=True)
            (config / 'config.yaml').write_text(
                'default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
                f'    model: fixture\n    base_url: http://127.0.0.1:{self._server.server_port}/v1\n'
                + self._config_suffix, encoding='utf-8')
            workdir = (self.root / self._cwd).resolve()
            assert workdir.is_relative_to(self.root)
            workdir.mkdir(parents=True, exist_ok=True)
            for name, content in self._files.items():
                path = (self.root / name).resolve()
                assert path.is_relative_to(self.root)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
            env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', COLORTERM='truecolor',
                       HOME=str(self.root), XDG_CONFIG_HOME=str(config.parent), LC_ALL='C.UTF-8',
                       SHELL='/bin/sh', TERM_LLM_SKIP_UPDATE_CHECK='1')
            env.update(self._env or {})
            env = {key: value for key, value in env.items() if value is not None}
            argv = [str(self._binary), 'chat', *self._args]
            self.pid, self.fd = pty.fork()
            if self.pid == 0:
                try:
                    self._server.server_close()
                    os.chdir(workdir)
                    self._set_size(0, *self._size)
                    os.execve(self._binary, argv, env)
                finally:
                    os._exit(127)
            self._thread = threading.Thread(target=self._server.serve_forever, args=(.02,), daemon=True)
            self._thread.start()
            self._ready()
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        self._stop.set()
        try:
            if self.pid and self.code is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    # pty.fork's child may not have entered its new session yet.
                    try:
                        os.kill(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                _, status = os.waitpid(self.pid, 0)
                self.code = os.waitstatus_to_exitcode(status)
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            if self._thread is not None and self._thread.ident is not None:
                self._server.shutdown()
                self._thread.join()
            if self._server is not None:
                self._server.server_close()
            if self._tmp is not None:
                self._tmp.cleanup()

    def _ready(self):
        deadline = time.monotonic() + 5
        while True:
            self.read(min(.025, max(0, deadline - time.monotonic())))
            _, entered, frame = self.raw.partition(_ALT_SCREEN)
            if entered and _visible(frame).strip():
                return
            if self._eof or time.monotonic() >= deadline:
                raise AssertionError(('no initial chat paint', self.text[-900:]))

    @staticmethod
    def _set_size(fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def resize(self, cols, rows):
        self._set_size(self.fd, cols, rows)

    def send(self, data):
        pending = memoryview(data.encode() if isinstance(data, str) else data)
        while pending:
            pending = pending[os.write(self.fd, pending):]

    def read(self, dt):
        """Collect PTY output for up to dt seconds (zero polls once)."""
        deadline = time.monotonic() + dt
        while self.fd is not None and not self._eof:
            if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            self.raw += data
            self._eof = not data
            if time.monotonic() >= deadline:
                break

    @property
    def text(self):
        """Visible text from all writes, not a snapshot of the current screen."""
        self.read(0)
        return _visible(self.raw)

    def expect_idle(self, timeout=5):
        """Wait for a new bottom-row repaint followed by a visible editor cursor.

        A streamed delta may be present before the completed turn is saved.
        A busy repaint also shows the model, but ends in a progress label.
        """
        deadline = time.monotonic() + timeout
        rows = termios.tcgetwinsize(self.fd)[0]
        paint = re.compile(rb'\x1b\[' + str(rows).encode() + rb';1H\x1b\[2K(.*?)\x1b\[\d+;\d+H\x1b\[\?25h', re.S)
        while True:
            self.read(0)
            for match in reversed(list(paint.finditer(self.raw))):
                status = _visible(match[1]).strip()
                end = len(_visible(self.raw[:match.end()]))
                if end <= self._offset:
                    break
                if status and not re.search(r'\b(?:Thinking|Responding)\b', status):
                    self._offset = end
                    return status
                break
            remaining = deadline - time.monotonic()
            if self._eof or remaining <= 0:
                raise AssertionError(('idle footer', self.text[-900:]))
            self.read(min(.025, remaining))

    def expect(self, text, timeout=5):
        deadline = time.monotonic() + timeout
        while True:
            history = self.text
            i = history.find(text, self._offset)
            if i >= 0:
                self._offset = i + len(text)
                return
            remaining = deadline - time.monotonic()
            if self._eof or remaining <= 0:
                raise AssertionError((text, history[-900:]))
            self.read(min(.025, remaining))

    def finish(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(('chat still running', self.text[-900:]))
            if self._eof:
                time.sleep(min(.004, remaining))
            else:
                self.read(min(.025, remaining))
        self.read(.025)
        return self.code

    def quit(self):
        self.send('/quit\r')
        return self.finish()
