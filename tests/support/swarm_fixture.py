"""Shared loopback-only Responses peer for the standalone wave 06 tests."""

import copy
import http.server
import json
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from chatgpt_driver import DISCOVERY_PATH, sse_chunks


MODEL = 'gpt-6.2-sol-medium'
SELECTOR = f'chatgpt:{MODEL}'
TOKEN = 'fake-swarm-test-only'
PREFIX = '/fixture/swarm/chatgpt/'
RESPONSES_PATH = PREFIX + 'responses'
_MAX_REQUEST = 8 << 20
_SOCKET_TIMEOUT = 3
_CLEANUP_TIMEOUT = 15


class SwarmFixture:
    """Serve reply(body, zero_based_index) on an isolated loopback proxy.

    A reply is text, an SSE event list, or (HTTP status, JSON/str/bytes body).
    Callbacks run concurrently without a fixture lock and must bound their
    waits. ``active``/``peak`` count admitted POST handlers preparing a reply,
    not ephemeral sockets that are closing after the client gets the reply.
    Counts and request/header snapshots are thread-safe.
    """

    def __init__(self, binary, reply):
        self.binary = str(Path(binary).resolve())
        self.reply = reply
        self.selector = SELECTOR
        self.token = TOKEN
        self.path = RESPONSES_PATH
        self.prefix = PREFIX
        self.discovery = {'revision': 1, 'providers': [{
            'id': 'chatgpt', 'family': 'inference', 'routes': [{
                'name': 'chatgpt', 'profile': 'chatgpt',
                'local_prefix': PREFIX, 'websocket': True,
            }],
        }]}
        self.stopping = threading.Event()
        self._changed = threading.Condition()
        self._gets = self._posts = self._active = self._peak = 0
        self._requests, self._headers, self._errors = [], [], []
        self._traffic = []
        self._connections = set()
        self._processes = []

    @property
    def gets(self):
        with self._changed:
            return self._gets

    @property
    def posts(self):
        with self._changed:
            return self._posts

    @property
    def active(self):
        with self._changed:
            return self._active

    @property
    def peak(self):
        with self._changed:
            return self._peak

    @property
    def requests(self):
        with self._changed:
            return copy.deepcopy(self._requests)

    @property
    def headers(self):
        with self._changed:
            return [header.copy() for header in self._headers]

    @property
    def traffic(self):
        """Parsed HTTP attempts, including rejected routes and credentials."""
        with self._changed:
            return copy.deepcopy(self._traffic)

    def wait_for_active(self, count, timeout=5):
        with self._changed:
            return self._changed.wait_for(lambda: self._active >= count, timeout)

    def _error(self, message):
        with self._changed:
            self._errors.append(message)

    def __enter__(self):
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_body(self, status, body, kind='application/json'):
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionError, TimeoutError):
                    # A cancellation test may deliberately drop the client.
                    pass

            def reject(self, status, reason):
                fixture._error(reason)
                self.send_body(status, b'{}')

            def valid(self, path):
                if self.path != path:
                    self.reject(404, f'unexpected {self.command} route')
                    return False
                if self.headers.get_all('Authorization') != [f'Bearer {TOKEN}']:
                    self.reject(401, f'invalid {self.command} authorization')
                    return False
                return True

            def record(self):
                entry = dict(method=self.command, path=self.path, body=None,
                             headers={k.lower(): v for k, v in self.headers.items()})
                fixture._traffic.append(entry)
                return entry

            def do_GET(self):
                with fixture._changed:
                    self.record()
                    index = fixture._gets
                    fixture._gets += 1
                if self.valid(DISCOVERY_PATH):
                    discovery = fixture.discovery
                    try:
                        body = json.dumps(discovery(index) if callable(discovery) else discovery)
                    except Exception as exc:
                        self.reject(500, f'discovery {index} failed: {exc!r}')
                        return
                    self.send_body(200, body.encode())

            def do_POST(self):
                with fixture._changed:
                    traffic = self.record()
                    fixture._posts += 1
                    fixture._headers.append(traffic['headers'])
                if not self.valid(RESPONSES_PATH):
                    return
                try:
                    lengths = self.headers.get_all('Content-Length', [])
                    if len(lengths) != 1 or not 0 < int(lengths[0]) <= _MAX_REQUEST:
                        raise ValueError
                    size = int(lengths[0])
                    payload = self.rfile.read(size)
                    if len(payload) != size:
                        raise ValueError
                    request = json.loads(payload)
                    if not isinstance(request, dict):
                        raise ValueError
                except (ValueError, TimeoutError):
                    self.reject(400, 'invalid POST JSON')
                    return

                with fixture._changed:
                    index = len(fixture._requests)
                    traffic['body'] = copy.deepcopy(request)
                    fixture._requests.append(traffic['body'])
                    fixture._active += 1
                    fixture._peak = max(fixture._peak, fixture._active)
                    fixture._changed.notify_all()
                try:
                    reply = fixture.reply(request, index)
                    if isinstance(reply, tuple):
                        status, body = reply
                        if not isinstance(body, (bytes, str)):
                            body = json.dumps(body)
                        if isinstance(body, str):
                            body = body.encode()
                        kind = 'application/json'
                    else:
                        status, body = 200, b''.join(sse_chunks(reply))
                        kind = 'text/event-stream'
                except Exception as exc:
                    fixture._error(f'reply {index} failed: {exc!r}')
                    status, body, kind = 500, b'{}', 'application/json'
                finally:
                    # End the live-response interval before giving the client
                    # enough bytes to start another turn. Otherwise a serial
                    # run can register phantom overlap in the handler epilogue.
                    with fixture._changed:
                        fixture._active -= 1
                        fixture._changed.notify_all()
                self.send_body(status, body, kind)

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True  # Bound shutdown ourselves, even for a broken callback.
            timeout = 0.05

            def get_request(self):
                conn, addr = super().get_request()
                conn.settimeout(_SOCKET_TIMEOUT)
                with fixture._changed:
                    fixture._connections.add(conn)
                return conn, addr

            def shutdown_request(self, conn):
                try:
                    super().shutdown_request(conn)
                finally:
                    with fixture._changed:
                        fixture._connections.discard(conn)
                        fixture._changed.notify_all()

            def handle_error(self, request, client_address):
                fixture._error('unexpected HTTP handler failure')

        self._temp = tempfile.TemporaryDirectory(prefix='blood-swarm-')
        self.root = Path(self._temp.name)
        try:
            self.server = Server(('127.0.0.1', 0), Handler)
            self.url = f'http://127.0.0.1:{self.server.server_port}'
            self.cwd = self.root / 'work'
            self.config = self.root / '.config/term-llm/config.yaml'
            cache = self.root / '.cache'
            data = self.root / '.local/share'
            state = self.root / '.local/state'
            runtime = self.root / 'runtime'
            tmp = self.root / 'tmp'
            for directory in (self.cwd, self.config.parent, cache, data, state, runtime, tmp):
                directory.mkdir(mode=0o700, parents=True)
            self.config.write_text(f'''default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    model: {MODEL}
proxy:
  url: {self.url}
  token: {TOKEN}
  providers: [chatgpt]
''', encoding='utf-8')
            self.config.chmod(0o600)
            self.env = dict(
                HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / '.config'),
                XDG_CACHE_HOME=str(cache), XDG_DATA_HOME=str(data), XDG_STATE_HOME=str(state),
                XDG_RUNTIME_DIR=str(runtime), TMPDIR=str(tmp), TERM_LLM_CONFIG=str(self.config),
                PATH='/usr/bin:/bin', TERM='xterm-256color', LC_ALL='C.UTF-8',
            )

            def accept_requests():
                while not self.stopping.is_set():
                    self.server.handle_request()

            self._thread = threading.Thread(target=accept_requests, daemon=True)
            self._thread.start()
        except BaseException:
            if hasattr(self, 'server'):
                self.server.server_close()
            self._temp.cleanup()
            raise
        return self

    def popen(self, *args, **kwargs):
        kwargs.setdefault('stdin', subprocess.DEVNULL)
        kwargs.setdefault('stdout', subprocess.PIPE)
        kwargs.setdefault('stderr', subprocess.PIPE)
        process = subprocess.Popen([self.binary, *map(str, args)], cwd=self.cwd,
                                   env=self.env, shell=False, **kwargs)
        self._processes.append(process)
        return process

    def run(self, *args, timeout=12, stdin=b''):
        process = self.popen(*args, stdin=subprocess.PIPE)
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=_SOCKET_TIMEOUT)
            raise
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)

    def __exit__(self, exc_type, *_):
        deadline = time.monotonic() + _CLEANUP_TIMEOUT

        def remaining():
            return max(0, deadline - time.monotonic())

        self.stopping.set()
        try:
            for process in self._processes:
                if process.poll() is None:
                    process.kill()
            self._thread.join(timeout=remaining())
            if self._thread.is_alive():
                self._error('loopback listener did not stop')
            self.server.server_close()
            with self._changed:
                connections = tuple(self._connections)
            for conn in connections:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            for process in self._processes:
                try:
                    process.wait(timeout=remaining())
                except subprocess.TimeoutExpired:
                    self._error('CLI process did not stop')
                finally:
                    for stream in (process.stdin, process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
            with self._changed:
                if not self._changed.wait_for(lambda: not self._connections, remaining()):
                    self._errors.append('loopback request handlers did not stop')
                errors = tuple(self._errors)
        finally:
            self._temp.cleanup()
        if exc_type is None and errors:
            raise AssertionError('; '.join(errors))
