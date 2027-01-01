"""Synthetic ChatGPT Responses proxy; loopback and fake credentials only."""

import http.server
import json
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


DISCOVERY_PATH = '/_proxy/client/v2/providers'
PREFIX = '/fixture/chatgpt/'


def sse_chunks(turn):
    if isinstance(turn, str):
        turn = [
            {'type': 'response.output_text.delta', 'delta': turn},
            {'type': 'response.completed', 'response': {
                'id': 'resp_fixture', 'status': 'completed', 'output': [],
                'usage': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 5},
            }},
        ]
    return [f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()
            for event in turn]


class GPT:
    def __enter__(self):
        self.binary = str(Path(sys.argv[1]).resolve())
        self.token = 'fake-test-only'
        self.path = PREFIX.rstrip('/') + '/responses'
        self.gets = 0
        self.requests = []
        self.headers = []
        self.status = 200
        self.error_headers = {}  # Added to every non-200 POST reply.
        self.get_status = 200
        self.catalog = None
        self.catalog_gets = 0
        self.get_headers = []
        self.discovery = {'revision': 1, 'providers': [{
            'id': 'chatgpt', 'family': 'inference', 'routes': [{
                'name': 'chatgpt', 'profile': 'chatgpt',
                'local_prefix': PREFIX, 'websocket': True,
            }],
        }]}
        self.turns = ['HELLO-GPT']
        self.gap = 0
        self.raw = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._errors = []

        class Fake(http.server.BaseHTTPRequestHandler):
            def log_message(handler, *args):
                pass

            def reply(handler, status, chunks, content_type='application/json', gap=0):
                try:
                    handler.send_response(status)
                    for key, value in (self.error_headers if status != 200 else {}).items():
                        handler.send_header(key, value)
                    handler.send_header('Content-Type', content_type)
                    handler.send_header('Content-Length', str(sum(map(len, chunks))))
                    handler.end_headers()
                    for i, chunk in enumerate(chunks):
                        if i and self._stop.wait(gap):
                            break
                        handler.wfile.write(chunk)
                        handler.wfile.flush()
                except (ConnectionError, TimeoutError):
                    pass  # Cancellation/timeout can close the client mid-stream.

            def reject(handler, status, message):
                with self._lock:
                    self._errors.append(message)
                handler.reply(status, [b'{}'])

            def valid(handler, path):
                if handler.path != path:
                    handler.reject(404, f'unexpected {handler.command} path')
                    return False
                if handler.headers.get_all('Authorization') != [f'Bearer {self.token}']:
                    handler.reject(401, f'invalid {handler.command} Authorization')
                    return False
                return True

            def do_GET(handler):
                models_path = PREFIX.rstrip('/') + '/models?client_version=0.177.1'
                if self.catalog is not None and handler.path == models_path:
                    if handler.valid(models_path):
                        with self._lock:
                            self.catalog_gets += 1
                        handler.reply(200, [json.dumps(self.catalog).encode()])
                    return
                with self._lock:
                    self.gets += 1
                    self.get_headers.append({k.lower(): v for k, v in handler.headers.items()})
                if handler.valid(DISCOVERY_PATH):
                    handler.reply(self.get_status, [json.dumps(self.discovery).encode()])

            def do_POST(handler):
                with self._lock:
                    self.headers.append({k.lower(): v for k, v in handler.headers.items()})
                if not handler.valid(self.path):
                    return
                try:
                    body = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                except (TypeError, ValueError, TimeoutError):
                    handler.reject(400, 'invalid POST JSON')
                    return
                with self._lock:
                    index = len(self.requests)
                    self.requests.append(body)
                # Consume each scripted turn once. Never repeat the last reply
                # on overflow, or a retry could silently pass a negative test.
                if index >= len(self.turns):
                    handler.reject(500, 'unexpected POST beyond scripted turns (possible retry)')
                    return
                # A callable turn writes its own response, for replies that
                # need a status, headers or pauses of their own.
                if callable(self.turns[index]):
                    try:
                        self.turns[index](handler, self._stop)
                    except (ConnectionError, TimeoutError):
                        pass
                    return
                if self.raw is not None:
                    kind = ('application/json' if self.status != 200 or
                            self.raw.lstrip().startswith(b'{') else 'text/event-stream')
                    handler.reply(self.status, [self.raw], kind)
                elif self.status != 200:
                    handler.reply(self.status, [b'{}'])
                else:
                    handler.reply(200, sse_chunks(self.turns[index]), 'text/event-stream', self.gap)

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = False  # Join request threads before checking violations.

            def get_request(server):
                conn, addr = super().get_request()
                conn.settimeout(3)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return conn, addr

        self._tmp = tempfile.TemporaryDirectory(prefix='blood-gpt-')
        self.root = Path(self._tmp.name)
        self.config = self.root / 'fixture.yaml'
        self.server = Server(('127.0.0.1', 0), Fake)
        self.config.write_text(f'''default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    model: gpt-6.2-sol-medium
proxy:
  url: http://127.0.0.1:{self.server.server_port}
  token: {self.token}
  providers: [chatgpt]
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.env = dict(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / '.config'),
                        TERM_LLM_CONFIG=str(self.config), TERM='xterm-256color',
                        LC_ALL='C.UTF-8', PATH='/usr/bin:/bin')
        self._thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        self._thread.start()
        return self

    def __exit__(self, exc_type, *_):
        self._stop.set()
        self.server.shutdown()
        self.server.server_close()
        self._thread.join()
        self._tmp.cleanup()
        if exc_type is None and self._errors:
            raise AssertionError('; '.join(self._errors))

    def run(self, *args, stdin=b'', timeout=12):
        return subprocess.run([self.binary, *map(str, args)], input=stdin, timeout=timeout,
                              cwd=self.root, env=self.env, capture_output=True)
