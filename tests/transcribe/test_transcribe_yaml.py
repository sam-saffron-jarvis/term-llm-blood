#!/usr/bin/env python3
"""Test strict transcribe YAML projection with a private numeric-loopback fixture."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import wave


MARKER = 'a47-yaml-dummy-scalar'
REPLY = b'{"text":"fixture transcript"}'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            size = 0
        if (self.path not in ('/whisper/inference', '/custom/v1/audio/transcriptions')
                or not 0 < size <= 4096 or len(self.rfile.read(size)) != size):
            self.send_error(400)
            return
        self.server.posts.append((self.path, self.headers.get_all('Authorization', [])))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(REPLY)))
        self.end_headers()
        self.wfile.write(REPLY)


class Fixture(HTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), Handler)
        self.connections = 0
        self.posts = []

    def get_request(self):
        peer, address = super().get_request()
        self.connections += 1
        peer.settimeout(2)
        return peer, address


def snapshot(origin, selector='local', *, transcription='', local='', custom='', unused='', root=''):
    return (
        f'TrAnScRiPtIoN:\n  PrOvIdEr: {selector}\n  MoDeL: {MARKER}-model\n{transcription}'
        'PrOvIdErS:\n'
        f'  LoCaL_WhIsPeR:\n    BaSe_Url: {origin}/whisper\n{local}'
        f'  CuStOm:\n    TyPe: openai_compatible\n    UrL: {origin}/custom/v1\n'
        f'    ApI_KeY: {MARKER}-bearer\n{custom}'
        f'  unused:\n    base_url: {origin}/unused\n{unused}'
        f'{root}'
    )


def run(binary, cwd, config, env, origin, settings, *flags):
    config.write_text(settings, encoding='utf-8')
    # No inherited settings; even a proxy-aware regression stays in the fixture.
    child_env = dict(env, HTTP_PROXY=origin, HTTPS_PROXY=origin, ALL_PROXY=origin,
                     http_proxy=origin, https_proxy=origin, all_proxy=origin)
    return subprocess.run(
        [str(binary), 'transcribe', 'fixture.wav', '--porcelain', *flags],
        cwd=cwd, env=child_env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
    )


def check_accepted(binary, cwd, config, env):
    with Fixture() as fixture:
        origin = f'http://127.0.0.1:{fixture.server_port}'
        # Too large for the projection packet, but within the config input cap.
        # Unrelated values and local credentials must not enter that packet.
        dummy = MARKER * 8192
        settings = dict(local=f'    ApI_KeY: {dummy}\n    HeAdErS: {{}}\n',
                        unused=f'    HeAdErS: {{X-Fixture: {dummy}}}\n')
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        try:
            for selector in ('local', 'custom'):
                result = run(binary, cwd, config, env, origin,
                             '---\n' + snapshot(origin, selector, **settings) + '...\n')
                assert result.returncode == 0, (selector, 'control failed', result.returncode)
                assert result.stdout == b'fixture transcript\n' and not result.stderr, (
                    selector, 'unexpected control output',
                )
        finally:
            fixture.shutdown()
            thread.join(timeout=3)
        assert fixture.connections == 2, 'unexpected control connections'
        assert fixture.posts == [('/whisper/inference', []),
                                 ('/custom/v1/audio/transcriptions', [f'Bearer {MARKER}-bearer'])], (
            'wrong control route or authorization',
        )


def rejected(origin):
    yield 'same-spelling duplicate provider field', snapshot(
        origin, transcription='  PrOvIdEr: local\n',
    ), ()
    yield 'folded duplicate transcription model despite override', snapshot(
        origin, transcription=f'  model: {MARKER}-second-model\n',
    ), ('--model', 'fixture-override')
    yield 'folded duplicate local endpoint', snapshot(
        origin, local=f'    base_url: {origin}/{MARKER}\n',
    ), ()
    yield 'folded duplicate selected custom credential', snapshot(
        origin, 'custom', custom=f'    api_key: {MARKER}-second-bearer\n',
    ), ()
    yield 'folded duplicate provider name', snapshot(
        origin, unused=f'  UNUSED: {{base_url: {origin}/{MARKER}}}\n',
    ), ()
    yield 'folded duplicate discarded provider field', snapshot(
        origin, unused=f'    BASE_URL: {origin}/{MARKER}\n',
    ), ()
    yield 'folded duplicate within discarded sequence', snapshot(
        origin, root=f'extensions: [{{Label: {MARKER}-first, label: {MARKER}-second}}]\n',
    ), ()
    yield 'folded duplicate within ignored selected-provider field', snapshot(
        origin, local=f'    model: {{Label: {MARKER}-first, label: {MARKER}-second}}\n',
    ), ()
    yield 'alias with discarded anchor despite provider override', snapshot(
        origin, root=f'extensions: [&fixture {MARKER}, *fixture]\n',
    ), ('--provider', 'local')
    yield 'unanchored alias within discarded custom provider', snapshot(
        origin, custom='    model: *absent\n',
    ), ()
    yield 'merge in selected provider', snapshot(
        origin, local=f'    <<: {{model: {MARKER}}}\n',
    ), ()
    yield 'merge within discarded sequence', snapshot(
        origin, root=f'extensions: [{{<<: {{label: {MARKER}}}}}]\n',
    ), ()
    yield 'explicit tag in selected provider', snapshot(
        origin, local=f'    api_key: !!str {MARKER}\n',
    ), ()
    yield 'explicit tag in discarded provider', snapshot(
        origin, unused=f'    settings: !fixture {{label: {MARKER}}}\n',
    ), ()
    yield 'second document with discarded marker', snapshot(
        origin, root=f'---\nextensions: [{MARKER}]\n',
    ), ()
    yield 'empty second document', snapshot(origin, root='---\n'), ()
    yield 'global null proxy', snapshot(origin, root='PrOxY: null\n'), ()
    yield 'unselected provider null proxy', snapshot(origin, unused='    PrOxY: null\n'), ()
    yield 'selected headers contain a secret', snapshot(
        origin, 'custom', custom=f'    HeAdErS: {{X-Fixture: {MARKER}}}\n',
    ), ()
    yield 'selected malformed empty headers', snapshot(origin, local='    HeAdErS: []\n'), ()
    yield 'discarded subtree nesting exceeds bound', snapshot(
        origin, root='extensions: ' + '[' * 40 + MARKER + ']' * 40 + '\n',
    ), ()
    yield 'discarded subtree node count exceeds bound', snapshot(
        origin, root='extensions: [' + ', '.join([MARKER] * 8193) + ']\n',
    ), ()


def check_rejected(binary, cwd, config, env):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.setblocking(False)
        origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
        for label, settings, flags in rejected(origin):
            try:
                result = run(binary, cwd, config, env, origin, settings, *flags)
            finally:
                # Reject even a TCP handshake, whether or not a POST was sent.
                try:
                    peer, _ = listener.accept()
                except BlockingIOError:
                    pass
                else:
                    peer.close()
                    raise AssertionError((label, 'forbidden TCP connection'))
            assert result.returncode > 0 and not result.stdout and result.stderr.strip(), (
                label, 'expected sanitized denial', result.returncode,
            )
            assert MARKER.encode() not in result.stderr and origin.encode() not in result.stderr, (
                label, 'config value leaked through diagnostics',
            )


def main(binary, cwd):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = cwd / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    with wave.open(str(cwd / 'fixture.wav'), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\x00\x80\xff\x7f' * 16)
    check_accepted(binary, cwd, config, env)
    check_rejected(binary, cwd, config, env)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/blood-term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a47-yaml-') as temp:
        main(binary, Path(temp))
    print('OK: transcribe YAML projection rejects unsafe input before connecting')
