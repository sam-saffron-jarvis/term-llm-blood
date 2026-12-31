#!/usr/bin/env python3
"""Zen delegation fails closed using an executable-only, loopback fixture."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


MODEL = 'deepseek-v4-flash'
SIMILAR = MODEL + '-extra'
TOKEN = 'synthetic-zen-proxy-token-1234'
DIRECT_KEY = 'synthetic-zen-direct-key-1234'
DETAIL = 'synthetic-upstream-detail-do-not-echo'
ANSWER = 'Synthetic Zen answer.'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/zen/'
CATALOG = MOUNT + 'models'
CHAT = MOUNT + 'chat/completions'
DIRECT = '/direct-trap'


def discovery(profile, mount, allowed):
    return {'revision': 1, 'providers': [{
        'id': 'zen', 'family': 'inference',
        'routes': [{'name': 'zen-fixture', 'profile': profile,
                    'local_prefix': mount, 'websocket': False}],
        'config': {'allowed_models': allowed},
    }]}


def stream():
    chunks = [({'role': 'assistant', 'content': ANSWER}, None), ({}, 'stop')]
    return ''.join('data: ' + json.dumps({
        'id': 'zen-fixture', 'object': 'chat.completion.chunk', 'model': MODEL,
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }) + '\n\n' for delta, finish in chunks) + 'data: [DONE]\n\n'


def check(binary):
    routes = {('GET', DISCOVERY): 'discovery', ('GET', CATALOG): 'catalog',
              ('POST', CHAT): 'inference', ('GET', DIRECT + '/models'): 'direct catalog',
              ('POST', DIRECT + '/chat/completions'): 'direct inference'}
    catalog = {'object': 'list', 'data': [{'id': MODEL}]}
    requests = []
    replies = {}
    failures = {}

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def handle_request(self):
            operation = routes.get((self.command, self.path), 'unexpected request')
            authorized = self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']
            requests.append((operation, authorized))
            if self.command == 'POST':
                self.rfile.read(min(int(self.headers.get('Content-Length', '0')), 65536))
            status = failures.get(operation, 200)
            mime = 'application/json'
            if operation.startswith('direct '):
                # A real fallback would be observable even if it subsequently succeeded.
                payload = catalog if operation == 'direct catalog' else stream()
            elif not authorized or operation not in replies:
                status, payload = 403, {}
            elif status != 200:
                payload = {'error': {'message': f'{DETAIL} {TOKEN}'}}
            else:
                payload = replies[operation]
            if isinstance(payload, str):
                mime = 'text/event-stream'
            else:
                payload = json.dumps(payload)
            body = payload.encode()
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

        do_GET = do_POST = do_CONNECT = do_HEAD = handle_request

    with tempfile.TemporaryDirectory(prefix='blood-a34-zendeny-') as temp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_DATA_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        exe = Path(env['PATH']) / 'term-llm'
        shutil.copy2(binary, exe)  # Do not copy a provider SDK sibling.
        origin = f'http://127.0.0.1:{server.server_port}'
        # Trap even requests to an implicit default host; never forward CONNECT.
        for key in ('http_proxy', 'https_proxy', 'all_proxy'):
            env[key] = env[key.upper()] = origin
        env['no_proxy'] = env['NO_PROXY'] = '127.0.0.1'
        config = root / 'fixture.yaml'
        config.touch(mode=0o600)
        ask = ('ask', '--text', '--no-spinner', '--no-search', '--tools', 'none',
               '-p', f'zen:{MODEL}', 'Synthetic Zen delegation check.')
        refresh = ('models', '-p', 'zen', '--refresh', '--json')

        def run(case, args, expected, *, profile='zen', mount=MOUNT, local=MODEL,
                remote=MODEL, failure=None, error=None):
            requests.clear()
            failures.clear()
            if failure is not None:
                operation, status = failure
                failures[operation] = status
                error = f'http {status}'
            replies.update(discovery=discovery(profile, mount, [remote]),
                           catalog=catalog, inference=stream())
            config.write_text(f'''default_provider: zen
providers:
  zen:
    base_url: {origin}{DIRECT}
    api_key: {DIRECT_KEY}
    model: {MODEL}
    allowed_models: [{local}]
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [zen]
sessions:
  enabled: false
''', encoding='utf-8')
            proc = subprocess.run([exe, '--config', config, '--no-session', *args],
                                  cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, encoding='utf-8', timeout=12)
            output = proc.stdout + proc.stderr
            assert not any(s in output for s in (TOKEN, DIRECT_KEY, DETAIL)), (case, 'leaked input')
            assert 'provider-sdk' not in proc.stderr.lower(), (case, 'SDK fallback')
            assert requests == [(op, True) for op in expected], (case, requests)
            if error is not None:
                assert proc.returncode > 0 and not proc.stdout, (case, proc.returncode)
                diagnostic = proc.stderr.lower()
                assert diagnostic.strip() and error in diagnostic, (case, 'wrong diagnostic')
            else:
                assert proc.returncode == 0 and not proc.stderr, (case, proc.returncode)
            return proc.stdout

        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            assert run('ask control', ask, ['discovery', 'inference']).strip() == ANSWER
            listed = run('refresh control', refresh, ['discovery', 'catalog'])
            assert [entry['id'] for entry in json.loads(listed)] == [MODEL]
            for verb, args in [('ask', ask), ('refresh', refresh)]:
                run(verb + ' wrong profile', args, ['discovery'],
                    profile='openai-compatible', error='no compatible inference route')
                run(verb + ' unsafe mount', args, ['discovery'],
                    mount='/fixture/zen/../direct-trap/', error='unsafe proxy discovery route')
                run(verb + ' discovery failure', args, ['discovery'], failure=('discovery', 503))
            run('remote model denied', ask, ['discovery'], remote=SIMILAR, error='allowed_models')
            run('local model denied', ask, [], local=SIMILAR, error='allowed_models')
            run('catalog failure', refresh, ['discovery', 'catalog'], failure=('catalog', 503))
            for status in (429, 503):
                run('inference failure', ask, ['discovery', 'inference'],
                    failure=('inference', status))
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: Zen delegation denies invalid routes/models and never retries or falls back')
