"""Private loopback and real-terminal fixture for multi-file edit boundary tests."""

from collections.abc import Mapping
from contextlib import contextmanager, ExitStack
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


_TIMEOUT = 10
_MAX_REQUEST = 8 * 1024 * 1024
_CSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')


def _stream(path, text):
    midpoint = len(text) // 2
    parts = [part for part in (text[:midpoint], text[midpoint:]) if part]
    if path == '/api/chat':
        rows = [{'model': 'fixture', 'message': {'role': 'assistant', 'content': part},
                 'done': False} for part in parts]
        rows.append({'model': 'fixture', 'message': {'role': 'assistant', 'content': ''},
                     'done': True, 'done_reason': 'stop', 'prompt_eval_count': 2, 'eval_count': 3})
        return 'application/x-ndjson', [json.dumps(row).encode() + b'\n' for row in rows]
    rows = [{'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': part},
                          'finish_reason': None}]} for part in parts]
    rows.append({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})
    packets = [b'data: ' + json.dumps(row).encode() + b'\n\n' for row in rows]
    return 'text/event-stream', packets + [b'data: [DONE]\n\n']


class _Terminal:
    def __init__(self, fixture, args, rows, cols, preexec_fn):
        if any(type(size) is not int or not 1 <= size <= 65535 for size in (rows, cols)):
            raise ValueError('PTY rows and cols must be positive unsigned shorts')
        self.fixture = fixture
        self.output = bytearray()
        self.offset = 0
        self.eof = False
        master, slave = pty.openpty()
        self.fd = master
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
            os.set_blocking(master, False)
            self.proc = subprocess.Popen(fixture.argv(*args), cwd=fixture.root, env=fixture.env,
                                         stdin=slave, stdout=slave, stderr=slave,
                                         start_new_session=True, preexec_fn=preexec_fn)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)

    def _read(self, timeout):
        if self.eof or not select.select([self.fd], [], [], timeout)[0]:
            return False
        try:
            chunk = os.read(self.fd, 65536)
        except BlockingIOError:
            return False
        except OSError as exc:
            if exc.errno != errno.EIO:  # Linux PTY when the last slave closes.
                raise
            chunk = b''
        self.eof = not chunk
        self.output.extend(chunk)
        return bool(chunk)

    def expect(self, needle):
        """Wait for nonempty bytes in visible output, in the order expected."""
        if not isinstance(needle, bytes) or not needle:
            raise ValueError('PTY expectation must be nonempty bytes')
        deadline = time.monotonic() + _TIMEOUT
        while True:
            self.fixture._check_server()
            visible = _CSI.sub(b'', self.output).replace(b'\r', b'')
            index = visible.find(needle, self.offset)
            if index >= 0:
                self.offset = index + len(needle)
                return
            left = deadline - time.monotonic()
            if left <= 0 or self.eof:
                raise AssertionError(('missing PTY text', needle, bytes(self.output[-2048:])))
            self._read(min(.05, left))

    def send(self, data):
        """Write exactly the caller's bytes; never send an implicit decision."""
        if not isinstance(data, bytes):
            raise TypeError('PTY input must be bytes')
        remaining = memoryview(data)
        deadline = time.monotonic() + _TIMEOUT
        while remaining:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.fd], [], left)[1]:
                raise AssertionError('PTY input timed out')
            try:
                remaining = remaining[os.write(self.fd, remaining):]
            except BlockingIOError:
                continue

    def finish(self):
        """Wait for exit and return its status and the complete raw capture."""
        deadline = time.monotonic() + _TIMEOUT
        while True:
            self.fixture._check_server()
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(('PTY exit timed out', bytes(self.output[-2048:])))
            if self.proc.poll() is not None:
                if not self._read(0):
                    return self.proc.returncode, bytes(self.output)
            elif self.eof:
                try:
                    self.proc.wait(timeout=min(.05, left))
                except subprocess.TimeoutExpired:
                    pass
            else:
                self._read(min(.05, left))

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=_TIMEOUT)
        finally:
            os.close(self.fd)


class Fixture:
    """Supply deterministic proposals through the CLI's real Ollama provider."""

    def __init__(self, exe, files, reply, *, edit_config=None, reply_gate=None):
        self.exe = Path(exe)
        if not self.exe.is_absolute() or not self.exe.is_file() or not os.access(self.exe, os.X_OK):
            raise ValueError('fixture exe must be an absolute executable file')
        if not isinstance(files, Mapping):
            raise TypeError('fixture files must map relative paths to bytes')
        self._files = {}
        for name, data in files.items():
            path = Path(name)
            if path.is_absolute() or not path.parts or '..' in path.parts or '\x00' in str(path):
                raise ValueError('fixture file must be a relative path inside its workspace')
            if path in self._files or not isinstance(data, bytes):
                raise ValueError('fixture files must have distinct paths and byte contents')
            self._files[path] = data
        if not isinstance(reply, str) and not callable(reply):
            raise TypeError('fixture reply must be text or a callable returning text')
        if reply_gate is not None and not isinstance(reply_gate, threading.Event):
            raise TypeError('reply_gate must be a threading.Event')
        if edit_config is not None:
            if not isinstance(edit_config, str) or '\x00' in edit_config:
                raise ValueError('edit_config must be a synthetic YAML edit: stanza')
            lines = [line for line in edit_config.splitlines()
                     if line.strip() and not line.lstrip().startswith('#')]
            if (not lines or not re.match(r'^edit:(?:\s|$)', lines[0])
                    or any(not line.startswith(' ') for line in lines[1:])):
                raise ValueError('edit_config may only contain the top-level edit: stanza')
        self._reply = reply
        self._reply_gate = reply_gate
        self._edit_config = edit_config
        self.requests = []
        self.posted = threading.Event()
        self._errors = []
        self._closing = threading.Event()

    def _check_server(self):
        if self._errors:
            raise AssertionError('multi-file edit loopback fixture failed') from self._errors[0]

    def _wait_reply(self):
        if self._reply_gate is None:
            return True
        deadline = time.monotonic() + _TIMEOUT
        while not self._closing.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('fixture reply gate was not released')
            if self._reply_gate.wait(min(.05, left)):
                return not self._closing.is_set()
        return False

    def _handler(self):
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(_TIMEOUT)
                super().setup()

            def log_message(self, *_):
                pass

            def _send(self, status, mime, packets):
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', mime)
                    self.send_header('Content-Length', str(sum(map(len, packets))))
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(packet)
                        self.wfile.flush()
                except ConnectionError:
                    pass  # The caller may deliberately cancel the CLI.

            def do_POST(self):
                try:
                    if self.path not in ('/api/chat', '/v1/chat/completions'):
                        raise ValueError('unexpected fixture endpoint')
                    length = int(self.headers['Content-Length'])
                    if not 0 < length <= _MAX_REQUEST:
                        raise ValueError('invalid fixture request length')
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise ValueError('incomplete fixture POST')
                    request = json.loads(body)
                    if not isinstance(request, dict):
                        raise ValueError('fixture expected a JSON object')
                    fixture.requests.append(request)
                    fixture.posted.set()
                    if not fixture._wait_reply():
                        return
                    text = fixture._reply(request) if callable(fixture._reply) else fixture._reply
                    if not isinstance(text, str):
                        raise TypeError('fixture callback must return text')
                    mime, packets = _stream(self.path, text)
                    self._send(200, mime, packets)
                except Exception as exc:
                    fixture._errors.append(exc)
                    self._send(500, 'application/json', [b'{"error":"loopback fixture failed"}'])

        return Handler

    def __enter__(self):
        with ExitStack() as cleanup:
            base = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix='edit-')))
            self.root = base / 'workspace'
            dirs = dict(HOME=base / 'home', XDG_CONFIG_HOME=base / 'config',
                        XDG_DATA_HOME=base / 'data', XDG_STATE_HOME=base / 'state',
                        XDG_CACHE_HOME=base / 'cache', XDG_RUNTIME_DIR=base / 'runtime',
                        TMPDIR=base / 'tmp', XDG_CONFIG_DIRS=base / 'system-config',
                        XDG_DATA_DIRS=base / 'system-data')
            for directory in (self.root, *dirs.values()):
                directory.mkdir(mode=0o700)
            self.env = {key: str(value) for key, value in dirs.items()}
            self.env.update(PATH='/usr/bin:/bin', LC_ALL='C.UTF-8', TERM='xterm-256color',
                            TERM_LLM_SKIP_UPDATE_CHECK='1', TMP=self.env['TMPDIR'],
                            TEMP=self.env['TMPDIR'])
            for path, data in self._files.items():
                target = self.root / path
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                target.write_bytes(data)

            server = cleanup.enter_context(http.server.ThreadingHTTPServer(
                ('127.0.0.1', 0), self._handler()))
            config = dirs['XDG_CONFIG_HOME'] / 'term-llm' / 'config.yaml'
            config.parent.mkdir(mode=0o700)
            config.write_text('default_provider: ollama\nproviders:\n  ollama:\n'
                              '    type: ollama\n    model: fixture\n'
                              f'    base_url: http://127.0.0.1:{server.server_port}\n'
                              + ((self._edit_config + '\n') if self._edit_config else ''),
                              encoding='utf-8')
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05})
            thread.start()

            def stop():
                self._closing.set()
                server.shutdown()
                thread.join()

            cleanup.callback(stop)
            self._cleanup = cleanup.pop_all()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._cleanup.close()
        if exc is None:
            self._check_server()
        elif self._errors and hasattr(exc, 'add_note'):
            exc.add_note(f'multi-file edit loopback fixture also failed: {self._errors[0]!r}')

    def argv(self, *args):
        return [str(self.exe), 'edit', '-p', 'ollama:fixture', *map(str, args)]

    def run(self, *args, input=None):
        if input is not None and not isinstance(input, bytes):
            raise TypeError('fixture stdin must be bytes or None')
        stdin = {'stdin': subprocess.DEVNULL} if input is None else {'input': input}
        try:
            result = subprocess.run(self.argv(*args), cwd=self.root, env=self.env,
                                    capture_output=True, timeout=_TIMEOUT, **stdin)
        except subprocess.TimeoutExpired:
            self._check_server()
            raise
        self._check_server()
        return result

    @contextmanager
    def pty(self, *args, rows=60, cols=100, preexec_fn=None):
        session = _Terminal(self, args, rows, cols, preexec_fn)
        try:
            yield session
        finally:
            session.close()
        self._check_server()
