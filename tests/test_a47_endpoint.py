#!/usr/bin/env python3
"""Reject unsafe local transcription roots before connecting to the origin."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import wave


CANARY = 'a47-private-endpoint-marker'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get('Content-Length', '0'))
        if self.path != '/fixture/inference' or not 0 < size <= 16384:
            self.send_error(400)
            return
        if len(self.rfile.read(size)) != size:
            self.send_error(400)
            return
        reply = b'{"text":"endpoint control"}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


class Fixture(HTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), Handler)

    def get_request(self):
        peer, address = super().get_request()
        peer.settimeout(2)
        return peer, address


def rejected_cases(origin, authority):
    for label, root in (
        ('query', f'{origin}/fixture?key={CANARY}'),
        ('fragment', f'{origin}/fixture#{CANARY}'),
        ('userinfo', f'http://{CANARY}@{authority}/fixture'),
        ('encoded separator', f'{origin}/fixture/%2F{CANARY}'),
        ('encoded dot segment', f'{origin}/fixture/%2e%2E/{CANARY}'),
        ('dot segment', f'{origin}/fixture/./{CANARY}'),
        ('parent segment', f'{origin}/fixture/../{CANARY}'),
        ('environment placeholder', f'{origin}/fixture/$A47_ENDPOINT/{CANARY}'),
    ):
        yield label, root, None
    yield 'invalid url must win over base_url', origin + '/fixture', f'https://{authority}/{CANARY}'


def main(binary, root):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    with wave.open(str(root / 'fixture.wav'), 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\x00\x80\xff\x7f')

    def run(base_url, url=None):
        settings = 'providers:\n  local_whisper:\n'
        settings += f'    base_url: {json.dumps(base_url)}\n'
        if url is not None:
            settings += f'    url: {json.dumps(url)}\n'
        config.write_text(settings, encoding='utf-8')
        return subprocess.run(
            [str(binary), 'transcribe', 'fixture.wav', '--provider', 'local', '--porcelain'],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
        )

    with Fixture() as fixture:
        authority = f'127.0.0.1:{fixture.server_port}'
        origin = f'http://{authority}'
        for name in ('http_proxy', 'https_proxy', 'all_proxy'):
            env[name] = env[name.upper()] = origin

        # Guard against a missing command or broken setup making every negative pass.
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        try:
            result = run(origin + '/fixture')
            assert result.returncode == 0, ('valid endpoint control failed', result.returncode)
            assert result.stdout == b'endpoint control\n' and result.stderr == b'', 'wrong control output'
        finally:
            fixture.shutdown()
            thread.join(timeout=3)

        # Leave the very same socket listening but unserved. The accept queue
        # records even a completed handshake that sent no HTTP and then closed.
        fixture.socket.setblocking(False)
        for label, base_url, url in rejected_cases(origin, authority):
            try:
                result = run(base_url, url)
            finally:
                try:
                    peer, _ = fixture.socket.accept()
                except BlockingIOError:
                    pass
                else:
                    peer.close()
                    raise AssertionError((label, 'rejected endpoint connected to the loopback fixture'))
            assert result.returncode > 0 and not result.stdout and result.stderr.strip(), (
                label, 'expected nonzero exit, no stdout, and a diagnostic', result.returncode,
            )
            assert not any(value.encode() in result.stderr for value in (CANARY, authority)), (
                label, 'endpoint disclosed in diagnostic',
            )


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    executable = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a47-endpoint-') as temp:
        main(executable, Path(temp))
    print('OK: unsafe local transcription roots rejected without connecting or disclosure')
