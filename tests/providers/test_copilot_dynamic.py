#!/usr/bin/env python3
"""Exercise catalog-driven Copilot protocol selection and terminal failures on loopback."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from uuid import uuid4

sys.dont_write_bytecode = True
from opencode_fixture import answer, resp


DISCOVERY = '/_proxy/client/v2/providers'
CHAT = '/chat/completions'
RESPONSES = '/responses'
OUTPUT_LIMIT = 3072


def sse(route, text):
    events = answer(text) if route == CHAT else resp(text)
    return b''.join(f'data: {json.dumps(row)}\n\n'.encode() for row in events) + b'data: [DONE]\n\n'


class Peer(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def send_doc(self, status, doc):
        self.reply(status, 'application/json', json.dumps(doc).encode())

    def reply(self, status, mime, data):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass

    def route(self):
        case = self.server.case
        key = (self.command, self.path)
        case['trace'].append(key)
        if self.headers.get_all('Authorization') != ['Bearer ' + case['token']]:
            self.send_doc(403, {'error': 'no fixture authorization'})
            return
        if key == ('GET', DISCOVERY):
            self.send_doc(200, {'revision': 1, 'providers': [{
                'id': 'copilot', 'family': 'inference',
                'routes': [{'name': 'copilot', 'profile': 'copilot',
                            'local_prefix': case['mount'], 'websocket': False}],
                'config': {'allowed_models': [case['allowed']]},
            }]})
            return
        if key == ('GET', case['mount'] + 'models'):
            self.send_doc(200, {'data': [{
                'id': case['model'], 'vendor': 'Fixture', 'model_picker_enabled': True,
                'policy': {'state': 'enabled'}, 'supported_endpoints': case['endpoints'],
                'capabilities': {'type': 'chat', 'limits': {
                    'max_prompt_tokens': 49152, 'max_output_tokens': OUTPUT_LIMIT,
                }},
            }]})
            return
        routes = {('POST', case['mount'].rstrip('/') + route): route for route in (CHAT, RESPONSES)}
        if key not in routes:
            # Includes absolute proxy requests, token exchange, and the public catalog override.
            self.send_doc(403, {'error': 'fixture only; no forwarding'})
            return
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size < 1024 * 1024:
                raise ValueError('invalid inference request size')
            body = json.loads(self.rfile.read(size))
        except (ValueError, TimeoutError):
            self.send_doc(400, {'error': 'invalid fixture request'})
            return
        route = routes[key]
        case['posts'].append((route, body))
        if case['error_status'] and route == case['expected'] and len(case['posts']) == 1:
            self.send_doc(case['error_status'], {'error': {'message': 'synthetic upstream rejection'}})
            return
        # Make second attempts and either route observably successful so a broken client
        # cannot hide a retry or reroute behind the same terminal upstream error.
        self.reply(200, 'text/event-stream', sse(route, case['reply']))

    do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route


def exercise(source, root, peer, model, label, endpoints, expected, *, blocked=False, error_status=None):
    private = root / label
    private.mkdir(mode=0o700)
    env = {'TERM': 'dumb', 'NO_COLOR': '1', 'LC_ALL': 'C.UTF-8',
           'TERM_LLM_SKIP_UPDATE_CHECK': '1', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null'}
    for key in ('PATH', 'HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        directory = private / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    work = private / 'work'
    work.mkdir(mode=0o700)
    binary = Path(env['PATH']) / 'term-llm'
    shutil.copy2(source, binary)
    assert not binary.is_symlink() and not binary.samefile(source)
    assert list(binary.parent.iterdir()) == [binary]

    origin = f'http://127.0.0.1:{peer.server_port}'
    # No inherited environment. Any standard external HTTP path meets a rejecting
    # local proxy; the optional public catalog also points at this disposable peer.
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env[key] = env[key.lower()] = origin
    env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
    env['OPENCODE_CATALOG_BASE_URL'] = origin + '/unexpected-public-catalog'
    token = 'synthetic-b8i-' + uuid4().hex
    mount = '/fixture/' + uuid4().hex + '/custom-copilot/'
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    config.write_text(f'''\
default_provider: copilot
provider_discovery: config
providers:
  copilot:
    model: {model}
    allowed_models: [{model}]
proxy:
  url: {origin}
  token: {token}
  providers: [copilot]
skills:
  enabled: false
''', encoding='utf-8')
    prompt = 'Synthetic dynamic Copilot request ' + uuid4().hex
    case = {'model': model, 'allowed': 'different-fixture-model' if blocked else model,
            'token': token, 'mount': mount, 'endpoints': endpoints, 'expected': expected,
            'error_status': error_status, 'reply': 'Synthetic streamed answer ' + uuid4().hex,
            'trace': [], 'posts': []}
    peer.case = case
    result = subprocess.run(
        [binary, 'ask', '--text', '--no-session', '--no-search',
         '--approval', 'prompt', '--max-output-tokens', '9000', '-p', f'copilot:{model}', prompt],
        cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=8,
    )
    output = result.stdout + result.stderr
    assert token not in output, (label, 'proxy token appeared in output')
    assert list(binary.parent.iterdir()) == [binary]
    diagnostic = (label, result.returncode, case['trace'], result.stdout, result.stderr)
    discover = ('GET', DISCOVERY)
    catalog = ('GET', mount + 'models')
    if blocked:
        # A denied selection must not infer even though the catalog would serve
        # this exact model. Do not tie the check to eager vs. lazy catalog fetch.
        assert case['trace'] in ([discover], [discover, catalog]), diagnostic
        assert not case['posts'] and result.returncode != 0 and not result.stdout.strip(), diagnostic
        assert 'allowed_models' in result.stderr, diagnostic
    else:
        assert case['trace'] == [discover, catalog, ('POST', mount.rstrip('/') + expected)], diagnostic
        (route, body), = case['posts']
        assert route == expected and body['model'] == model and body['stream'] is True, diagnostic
        if route == CHAT:
            assert 'input' not in body and body['max_tokens'] == OUTPUT_LIMIT, diagnostic
            assert [m['content'] for m in body['messages'] if m['role'] == 'user'] == [prompt], diagnostic
        else:
            assert 'messages' not in body and body['max_output_tokens'] == OUTPUT_LIMIT, diagnostic
            assert [m['content'] for m in body['input'] if m.get('role') == 'user'] == [prompt], diagnostic
        if error_status:
            assert result.returncode != 0 and not result.stdout.strip(), diagnostic
            assert str(error_status) in result.stderr, diagnostic
        else:
            assert result.returncode == 0 and result.stdout.strip() == case['reply'], diagnostic
    print(f'{label}: ' + ' -> '.join(f'{method} {path.replace(mount, "<mount>/")}'
                                    for method, path in case['trace']))


def check(binary):
    model = 'unfamiliar-fixture-' + uuid4().hex
    with tempfile.TemporaryDirectory(prefix='b8i-dyn-', dir='/tmp') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer:
        thread = threading.Thread(target=peer.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            root = Path(tmp)
            exercise(binary, root, peer, model, 'chat-only', [CHAT], CHAT)
            exercise(binary, root, peer, model, 'responses-only', [RESPONSES], RESPONSES)
            exercise(binary, root, peer, model, 'both-prefer-chat', [RESPONSES, CHAT], CHAT)
            exercise(binary, root, peer, model, 'blocked-model', [RESPONSES], None, blocked=True)
            for status in (401, 422, 502):
                exercise(binary, root, peer, model, f'chat-error-{status}', [CHAT], CHAT, error_status=status)
                exercise(binary, root, peer, model, f'responses-error-{status}', [RESPONSES], RESPONSES,
                         error_status=status)
        finally:
            peer.shutdown()
            thread.join(timeout=3)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('PASS: scoped Copilot catalog routing and terminal upstream errors (loopback only)')
