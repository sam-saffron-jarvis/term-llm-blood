#!/usr/bin/env python3
"""A custom transcription POST must not follow a 307 or retry."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import wave


TOKEN = 'synthetic-a47-redirect-token'
PCM = b'\x00\xff\x80\x7f' * 32
REQUEST_PATH = '/fixture/v1/audio/transcriptions'


class RedirectHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.posts += 1
        size = self.headers.get('Content-Length', '')
        if (self.path != REQUEST_PATH
                or self.headers.get_all('Authorization', []) != ['Bearer ' + TOKEN]
                or not size.isascii() or not size.isdecimal() or len(size) > 4):
            self.send_error(400)
            return
        length = int(size)
        if not 0 < length <= 8192:
            self.send_error(400)
            return
        body = self.rfile.read(length)
        if len(body) != length or PCM not in body:
            self.send_error(400)
            return
        self.send_response(307)
        self.send_header('Location', self.server.destination)
        self.send_header('Content-Length', '0')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        self.server.redirects += 1


class Origin(HTTPServer):
    def __init__(self, destination):
        super().__init__(('127.0.0.1', 0), RedirectHandler)
        self.destination = destination
        self.connections = 0
        self.posts = 0
        self.redirects = 0
        self.handler_failed = False

    def get_request(self):
        peer, addr = super().get_request()
        self.connections += 1
        peer.settimeout(2)
        return peer, addr

    def handle_error(self, request, client_address):
        # Never expose wire input or handler exception details.
        self.handler_failed = True


def assert_no_pending_connection(listener, message):
    # Even a connect with no HTTP bytes leaves a pending handshake to detect.
    try:
        peer, _ = listener.accept()
    except BlockingIOError:
        return
    peer.close()
    raise AssertionError(message)


def check(binary, root):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    with wave.open(str(root / 'fixture.wav'), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(PCM)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as trap:
        trap.bind(('127.0.0.1', 0))
        trap.listen()
        trap.setblocking(False)
        trap_origin = f'http://127.0.0.1:{trap.getsockname()[1]}'
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = trap_origin
        for key in ('NO_PROXY', 'no_proxy'):
            env[key] = '127.0.0.1'
        with Origin(trap_origin + '/redirect-trap') as origin:
            config.write_text(
                'transcription:\n  provider: fixture\n'
                'providers:\n  fixture:\n    type: openai_compatible\n'
                f'    base_url: "http://127.0.0.1:{origin.server_port}/fixture/v1"\n'
                f'    api_key: "{TOKEN}"\n', encoding='utf-8',
            )
            stop = threading.Event()
            origin.timeout = 0.05

            def serve():
                while not stop.is_set():
                    origin.handle_request()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            result = None
            try:
                result = subprocess.run(
                    [str(binary), 'transcribe', 'fixture.wav', '--porcelain'], cwd=root, env=env,
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                )
            except subprocess.TimeoutExpired:
                pass  # Inspect the trap before reporting the watchdog failure.
            finally:
                stop.set()
                thread.join(timeout=3)

            assert not thread.is_alive(), 'redirect fixture did not stop'
            assert_no_pending_connection(trap, 'redirect or unexpected proxy connection reached the trap')
            # Catch retries still queued when the serving thread stopped.
            origin.socket.setblocking(False)
            assert_no_pending_connection(origin.socket, 'unexpected queued origin connection')
            assert result is not None, 'transcription exceeded the subprocess watchdog'
            assert not origin.handler_failed, 'redirect fixture handler failed'
            assert (origin.connections, origin.posts, origin.redirects) == (1, 1, 1), (
                'expected one valid origin POST and no retries',
                origin.connections, origin.posts, origin.redirects,
            )
            assert result.returncode > 0, 'redirect must fail with a nonzero exit status'
            assert not result.stdout, 'redirect printed a transcript'
            assert TOKEN.encode('ascii') not in result.stderr and PCM not in result.stderr, (
                'redirect diagnostic contained sensitive request data'
            )
            assert b'307' in result.stderr, 'redirect diagnostic did not identify the HTTP status'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/executable')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a47-redirect-') as temp:
        check(binary, Path(temp))
    print('OK: custom transcription rejects 307 without following or retrying')
