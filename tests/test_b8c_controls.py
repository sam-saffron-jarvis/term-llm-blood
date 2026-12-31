#!/usr/bin/env python3
"""Standalone Zen route controls with a non-forwarding loopback HTTP fixture."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time


MODEL = 'deepseek-v4-flash'
OTHER = 'fixture/other'
PROMPT = 'Check synthetic Zen routing.'
DIRECT_KEY = 'synthetic-b8c-controls-key'
PROXY_TOKEN = 'synthetic-b8c-controls-token'
PRIVATE_ERROR = 'synthetic-b8c-controls-private-body'
DISCOVERY = '/_proxy/client/v2/providers'
DIRECT = '/fixture/direct/zen'
DELEGATED = '/fixture/delegated/zen'
CHAT = '/chat/completions'
CATALOG = '/models'
DIRECT_REPLY = 'Native direct Zen fixture reply.'
DELEGATED_REPLY = 'Delegated Zen fixture reply.'
MODELS = ('models', '-p', 'zen', '--json')


def stream(model, text):
    chunks = [({'role': 'assistant', 'content': text}, None), ({}, 'stop')]
    return ''.join('data: ' + json.dumps({
        'id': 'synthetic-b8c-controls', 'object': 'chat.completion.chunk', 'model': model,
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }) + '\n\n' for delta, finish in chunks).encode() + b'data: [DONE]\n\n'


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *_args):
        pass

    def respond(self):
        server = self.server
        route = (self.command, self.path)
        expected_key = {
            ('GET', DISCOVERY): PROXY_TOKEN,
            ('GET', DELEGATED + CATALOG): PROXY_TOKEN,
            ('POST', DELEGATED + CHAT): PROXY_TOKEN,
            ('GET', DIRECT + CATALOG): DIRECT_KEY,
            ('POST', DIRECT + CHAT): DIRECT_KEY,
        }.get(route)
        authorized = bool(expected_key) and self.headers.get_all('Authorization') == [
            f'Bearer {expected_key}',
        ]
        server.requests.append((*route, authorized))
        status, mime, body = 403, 'application/json', b'{}'
        if authorized:
            status = server.failures.get(route, 200)
            if status != 200:
                body = json.dumps({'error': {'message': f'{PRIVATE_ERROR} {expected_key}'}}).encode()
            elif self.path == DISCOVERY:
                body = json.dumps({'revision': 1, 'providers': [{
                    'id': 'zen', 'family': 'inference',
                    'config': {'allowed_models': server.remote_allow},
                    'routes': [{'name': 'zen', 'profile': 'zen', 'local_prefix': DELEGATED + '/'}],
                }]}).encode()
            elif self.command == 'GET':
                body = json.dumps({'data': [{'id': m} for m in (MODEL, OTHER)]}).encode()
            else:
                length = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(length) if 0 < length <= 65536 else b''
                payload = json.loads(raw or b'{}')
                user_messages = [m.get('content') for m in payload.get('messages', [])
                                 if m.get('role') == 'user']
                if (payload.get('model') != MODEL or payload.get('stream') is not True
                        or 'input' in payload or user_messages != [PROMPT]
                        or any(s.encode() in raw for s in (DIRECT_KEY, PROXY_TOKEN))):
                    status = 400
                else:
                    mime = 'text/event-stream'
                    reply = DIRECT_REPLY if self.path == DIRECT + CHAT else DELEGATED_REPLY
                    body = stream(MODEL, reply)
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        if status in (429, 503):
            self.send_header('Retry-After', '0')
        self.end_headers()
        if self.command != 'HEAD':
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass

    # Absolute-form HTTP requests and CONNECT are logged and denied, never forwarded.
    do_GET = do_POST = do_HEAD = do_OPTIONS = do_CONNECT = respond


class Fixture:
    def __init__(self, source, root, server):
        self.server = server
        self.origin = f'http://127.0.0.1:{server.server_port}'
        self.deadline = time.monotonic() + 65
        for name in ('bin', 'home', 'workspace', 'tmp', 'config', 'data', 'cache', 'state', 'runtime'):
            (root / name).mkdir(mode=0o700)
        self.exe = root / 'bin' / 'term-llm'
        shutil.copyfile(source, self.exe)
        self.exe.chmod(0o700)
        assert list(self.exe.parent.iterdir()) == [self.exe]
        self.cwd = root / 'workspace'
        self.config = root / 'fixture.yaml'
        self.config.touch(mode=0o600)
        self.env = {
            f'XDG_{key}_HOME': str(root / key.lower()) for key in ('CONFIG', 'DATA', 'CACHE', 'STATE')
        }
        self.env.update(PATH=str(self.exe.parent), HOME=str(root / 'home'), TMPDIR=str(root / 'tmp'),
                        XDG_RUNTIME_DIR=str(root / 'runtime'), TERM='dumb', NO_COLOR='1',
                        LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('http_proxy', 'https_proxy', 'all_proxy'):
            self.env[key] = self.env[key.upper()] = self.origin
        self.env['no_proxy'] = self.env['NO_PROXY'] = '127.0.0.1'

    def configure(self, *, enabled=True, allowed=(MODEL,), delegated=False):
        proxy = f'proxy:\n  url: {self.origin}\n  token: {PROXY_TOKEN}\n  providers: [zen]\n'
        self.config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    enabled: {str(enabled).lower()}
    api_key: {DIRECT_KEY}
    base_url: {self.origin}{DIRECT}
    model: {MODEL}
    allowed_models: {json.dumps(allowed)}
sessions:
  enabled: false
''' + (proxy if delegated else ''), encoding='utf-8')

    def run(self, label, args, *requests, error=None):
        self.server.requests.clear()
        remaining = self.deadline - time.monotonic()
        assert remaining > 0, 'fixture exceeded its wall-clock budget'
        proc = subprocess.run([self.exe, '--config', self.config, *args], cwd=self.cwd,
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding='utf-8', timeout=min(5, remaining))
        assert not any(secret in proc.stdout + proc.stderr for secret in (
            DIRECT_KEY, PROXY_TOKEN, PRIVATE_ERROR,
        )), (label, 'private input or upstream response leaked')
        expected = [(method, path, True) for method, path in requests]
        assert self.server.requests == expected, (label, self.server.requests, expected)
        assert list(self.exe.parent.iterdir()) == [self.exe], (label, 'unexpected executable sibling')
        if error is not None:
            assert proc.returncode > 0 and not proc.stdout, (label, proc)
            diagnostic = proc.stderr.lower().replace('provider-sdk', 'provider sdk')
            hints = (error,) if isinstance(error, str) else error
            assert diagnostic.strip() and any(hint in diagnostic for hint in hints), (label, proc.stderr)
            assert 'provider sdk' not in diagnostic, (label, 'unexpected SDK fallback')
        else:
            assert proc.returncode == 0, (label, proc)
        return proc.stdout


@contextmanager
def fixture(source):
    with tempfile.TemporaryDirectory(prefix='b8c-controls-', dir='/tmp') as temp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.requests = []
        server.failures = {}
        server.remote_allow = [MODEL]
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield Fixture(source, Path(temp), server)
        finally:
            server.shutdown()
            worker.join(timeout=2)


def ask(model=MODEL):
    return ('ask', '--text', '--no-spinner', '--no-search', '--no-session', '--tools', 'none',
            '-p', f'zen:{model}', PROMPT)


def check_direct(f):
    f.configure()
    assert f.run('direct ask', ask(), ('POST', DIRECT + CHAT)).strip() == DIRECT_REPLY
    listed = f.run('direct catalog, exact allowlist', MODELS, ('GET', DIRECT + CATALOG))
    assert [entry['id'] for entry in json.loads(listed)] == [MODEL], listed
    f.run('disallowed model', ask(OTHER), error='allowed_models')
    f.run('invalid model identifier', ask('unsupported?query'), error='model')
    f.configure(allowed=('*',))
    # A malformed allowlist can be rejected at configuration indexing or at
    # explicit selection. Existing indexing marks invalid entries disabled.
    f.run('invalid model policy', ask(), error=('allowed_models', 'disabled'))
    f.configure(enabled=False)
    f.run('disabled ask', ask(), error='disabled')
    f.run('disabled catalog', MODELS, error='disabled')

    f.configure()
    for verb, path, args, diagnostic in (
        ('POST', DIRECT + CHAT, ask(), '503'),
        ('GET', DIRECT + CATALOG, MODELS, ('503', 'discovery failed')),
    ):
        f.server.failures[(verb, path)] = 503
        f.run(f'direct HTTP failure: {verb}', args, (verb, path), error=diagnostic)
    f.server.failures.clear()


def check_preflight(f):
    f.configure()
    original = f.config.read_text(encoding='utf-8')
    for label, config, error in (
        ('query', original.replace(DIRECT, DIRECT + '?bad=query'), 'endpoint'),
        ('managed header', original.replace('    model:', '    headers: {Host: fixture}\n    model:'), 'headers'),
        ('no key', original.replace(f'    api_key: {DIRECT_KEY}\n', ''), 'credentials'),
    ):
        f.config.write_text(config, encoding='utf-8')
        f.run(label, ask(), error=error)
        f.run(label, MODELS, error='discovery failed')

    for exclusion in ('providers: []', 'direct: [zen]'):
        proxy = f'proxy:\n  url: {f.origin}\n  token: {PROXY_TOKEN}\n  {exclusion}\n'
        f.config.write_text(original + proxy, encoding='utf-8')
        assert f.run(exclusion, ask(), ('POST', DIRECT + CHAT)).strip() == DIRECT_REPLY
        assert json.loads(f.run(exclusion, MODELS, ('GET', DIRECT + CATALOG))) == [{'id': MODEL}]

    # Supported by the sibling, but not the direct native adapter. No request
    # is permitted when a CLI-only copy cannot find its sibling.
    f.env['B8C_KEY'] = DIRECT_KEY
    for config in (original.replace(DIRECT_KEY, '${B8C_KEY}'),
                   original.replace('    model:', '    models: [{id: fixture, alias: custom}]\n    model:')):
        f.config.write_text(config, encoding='utf-8')
        f.server.requests.clear()
        proc = subprocess.run([f.exe, '--config', f.config, *ask()], cwd=f.cwd, env=f.env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        assert proc.returncode == 1 and not proc.stdout and not f.server.requests
        assert b'could not launch the provider SDK adapter' in proc.stderr
        assert DIRECT_KEY.encode() not in proc.stderr
        f.run('SDK-only listing', MODELS, error='discovery failed')


def check_delegated(f):
    # Preserve a completely valid direct route in config: stale route selection
    # or retries to it would be recorded and fail the ordered traffic assertion.
    f.configure(delegated=True)
    discover = ('GET', DISCOVERY)
    delegated_chat = ('POST', DELEGATED + CHAT)
    assert f.run('delegated ask', ask(), discover, delegated_chat).strip() == DELEGATED_REPLY
    listed = f.run('delegated catalog', MODELS, discover, ('GET', DELEGATED + CATALOG))
    assert [entry['id'] for entry in json.loads(listed)] == [MODEL], listed
    f.server.remote_allow = [OTHER]
    f.run('delegated remote denial', ask(), discover, error='allowed_models')
    f.server.remote_allow = [MODEL]
    f.server.failures[delegated_chat] = 503
    f.run('delegated HTTP failure', ask(), discover, delegated_chat, error='http 503')


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with fixture(Path(sys.argv[1])) as f:
        check_direct(f)
        check_preflight(f)
        check_delegated(f)
    print('OK: standalone Zen direct and delegated controls, allowlists and terminal HTTP failures')


if __name__ == '__main__':
    main()
