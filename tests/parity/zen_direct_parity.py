#!/usr/bin/env python3
"""Run the same offline, custom-base Zen journey on Go, the previous build, or this one.

Usage: python3 -B tests/parity/zen_direct_parity.py ABS_BINARY go|previous|current
Each run copies just the executable and uses disposable loopback and XDG state.
This tests wire behavior, not availability or pricing on the live service.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading


MOUNT = '/custom/zen'
CHAT = MOUNT + '/chat/completions'
MODELS = MOUNT + '/models'
KEY = 'synthetic-zen'
PROMPT = 'check'
DEFAULT = 'deepseek-v4-flash'
ALIAS = 'BiG PiCkLe'
CANONICAL = 'big-pickle'
OFFERED = (DEFAULT, 'fixture-standard')
FILTERED = (CANONICAL, 'bigpickle', 'BIG_PICKLE', 'big pickle', 'demo-free', 'UPPER-FREE')
REPLY = ('Direct Zen ', 'fixture reply.')


def stream(model):
    chunks = []
    deltas = ({'role': 'assistant', 'content': REPLY[0]}, {'content': REPLY[1]}, {})
    for delta, finish in zip(deltas, (None, None, 'stop')):
        chunk = {'id': 'chatcmpl-fixture', 'object': 'chat.completion.chunk',
                 'model': model, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        chunks.append(f'data: {json.dumps(chunk)}\n\n'.encode())
    return b''.join(chunks) + b'data: [DONE]\n\n'


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *_args):
        pass

    def reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def accept(self, path, raw=b''):
        authorized = self.headers.get_all('Authorization') == [f'Bearer {KEY}']
        self.server.calls.append((self.command, self.path, authorized,
                                  self.headers.get_content_type(), raw))
        if self.path == path and authorized:
            return True
        # Also acts as a non-forwarding proxy sink for unexpected external HTTP.
        self.reply(403, 'application/json', b'{}')
        return False

    def do_GET(self):
        if self.accept(MODELS):
            body = json.dumps({'data': [{'id': model} for model in FILTERED + OFFERED]}).encode()
            self.reply(200, 'application/json', body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(length) if 0 < length <= 65536 else b''
        if self.accept(CHAT, raw):
            try:
                request = json.loads(raw)
                model = request['model']
            except (ValueError, TypeError, KeyError):
                model = None
            if model not in (DEFAULT, CANONICAL):
                self.reply(400, 'application/json', b'{}')
                return
            self.reply(200, 'text/event-stream', stream(model))

    def do_CONNECT(self):
        self.accept(None)


def drive(source, mode):
    with tempfile.TemporaryDirectory(prefix='tl-') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        bin_dir = root / 'bin'
        bin_dir.mkdir(mode=0o700)
        binary = bin_dir / 'term-llm'
        shutil.copy2(source, binary)  # No SDK sibling, fallback executable, or symlink.
        cwd = root / 'workspace'
        cwd.mkdir(mode=0o700)
        url = f'http://127.0.0.1:{server.server_port}'
        env = dict(TERM='dumb', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1', PATH=str(bin_dir))
        for key in ('HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        env['XDG_CONFIG_DIRS'] = env['XDG_CONFIG_HOME']
        env['XDG_DATA_DIRS'] = env['XDG_DATA_HOME']
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'

        settings = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
        settings.mkdir(mode=0o700)
        config = settings / 'config.yaml'
        config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    api_key: {KEY}
    base_url: {url}{MOUNT}
    model: {DEFAULT}
''', encoding='utf-8')
        config.chmod(0o600)

        server.calls = []
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def run(*args):
            server.calls.clear()
            result = subprocess.run([str(binary), *args], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=15)
            calls = server.calls[:]
            assert KEY.encode() not in result.stdout + result.stderr, 'fixture key in CLI output'
            return result, calls

        def check(result, calls, method, path, old_message):
            if mode == 'previous':
                assert result.returncode == 1, f'{method}: previous build exit {result.returncode}, expected 1'
                assert old_message in result.stdout + result.stderr, f'{method}: wrong previous build error'
                assert not calls, f'{method}: previous build should fail before any HTTP'
                return None
            assert result.returncode == 0, (mode, method, 'unexpected exit', result.returncode,
                                            result.stderr.decode(errors='replace')[-300:])
            assert [(verb, uri, auth) for verb, uri, auth, _, _ in calls] == [(method, path, True)], (
                mode, method, 'unexpected HTTP sequence or authorization', len(calls)
            )
            return calls[0]

        def ask(selector, expected_model):
            result, calls = run('ask', '--text', '-p', f'zen:{selector}', PROMPT)
            old_message = (b'invalid provider model identifier' if selector == ALIAS
                           else b'could not launch the provider SDK adapter')
            call = check(result, calls, 'POST', CHAT, old_message)
            if call is not None:
                # The Go text renderer adds an extra terminal newline.
                assert result.stdout.rstrip(b'\n') == ''.join(REPLY).encode(), f'{mode}: wrong streaming reply'
                _, _, _, content_type, raw = call
                assert content_type == 'application/json' and KEY.encode() not in raw
                request = json.loads(raw)
                assert request.get('model') == expected_model, f'{mode}: wrong wire model'
                assert request.get('stream') is True and 'input' not in request, f'{mode}: wrong protocol'
                assert [m['content'] for m in request['messages'] if m['role'] == 'user'] == [PROMPT]

        try:
            ask(DEFAULT, DEFAULT)
            result, calls = run('models', '-p', 'zen', '--json')
            call = check(result, calls, 'GET', MODELS, b'model discovery failed')
            if call is not None:
                models = json.loads(result.stdout)
                assert sorted(model['id'] for model in models) == sorted(OFFERED), f'{mode}: wrong listed IDs'
                if mode == 'current':
                    assert all(model.keys() == {'id'} for model in models), 'the current build should emit IDs only'
            ask(ALIAS, CANONICAL)
        finally:
            server.shutdown()
            thread.join(timeout=3)

    if mode == 'previous':
        print('OK previous: direct ask cannot launch SDK; models fails discovery; spaced alias invalid; zero HTTP')
    else:
        print(f'OK {mode}: streamed direct Zen and normalized alias (2 authorized POSTs); '
              'listed only non-free IDs (1 authorized GET); no other HTTP')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        cli.error('binary must be an absolute path to an existing executable')
    drive(args.binary.resolve(), args.mode)
