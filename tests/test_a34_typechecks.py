#!/usr/bin/env python3
"""Discovery config.type must agree with the canonical delegated provider."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


PROVIDER = 'openrouter'
MODEL = 'fixture/typecheck'
TOKEN = 'synthetic-typecheck-proxy-token'
DIRECT_KEY = 'synthetic-typecheck-direct-key'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/typecheck/'
CHAT = MOUNT + 'chat/completions'
MODELS = MOUNT + 'models'
REPLY = 'compatible discovery type accepted'


def check(binary, root):
    requests = []
    remote_config = {'type': PROVIDER, 'allowed_models': [MODEL]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, payload, status=200, content_type='application/json'):
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            ok = self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']
            requests.append((self.command, self.path, ok))
            if not ok:
                self.reply({}, 401)
            return ok

        def do_GET(self):
            if not self.authorized():
                return
            if self.path == DISCOVERY:
                self.reply({'revision': 1, 'providers': [{
                    'id': PROVIDER, 'family': 'inference', 'config': remote_config,
                    'routes': [{'name': PROVIDER, 'profile': PROVIDER,
                                'local_prefix': MOUNT, 'websocket': False}],
                }]})
            elif self.path == MODELS:
                self.reply({'object': 'list', 'data': [{'id': MODEL}]})
            else:
                self.reply({}, 404)

        def do_POST(self):
            if not self.authorized():
                return
            if self.path != CHAT:
                self.reply({}, 404)
                return
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            if body.get('model') != MODEL or body.get('stream') is not True:
                self.reply({}, 400)
                return
            events = [{'id': 'fixture-chat', 'object': 'chat.completion.chunk', 'model': MODEL,
                       'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
                      for delta, finish in [({'role': 'assistant', 'content': REPLY}, None),
                                            ({}, 'stop')]]
            stream = ''.join(f'data: {json.dumps(event)}\n\n' for event in events)
            self.reply((stream + 'data: [DONE]\n\n').encode(), content_type='text/event-stream')

        def do_CONNECT(self):
            requests.append((self.command, self.path, False))
            self.reply({}, 403)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        exe = shutil.copy2(binary, root / 'term-llm')
        origin = f'http://127.0.0.1:{server.server_port}'
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_DATA_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = origin
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = root / 'fixture.yaml'
        config.write_text(f'''default_provider: {PROVIDER}
providers:
  {PROVIDER}:
    type: {PROVIDER}
    model: {MODEL}
    allowed_models: [{MODEL}]
    base_url: {origin}/direct-trap
    api_key: {DIRECT_KEY}
proxy:
  url: {origin}
  token: {TOKEN}
  providers: [{PROVIDER}]
sessions:
  enabled: false
''', encoding='utf-8')
        ask = ('ask', '--text', '--no-spinner', '--no-search', '--tools', 'none',
               '-p', f'{PROVIDER}:{MODEL}', 'synthetic typecheck prompt')
        models = ('models', '-p', PROVIDER, '--json', '--refresh')

        def run(args, *, dispatch=None):
            requests.clear()
            result = subprocess.run([exe, '--config', config, *args], cwd=root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)
            assert all(value not in result.stdout + result.stderr for value in (TOKEN, DIRECT_KEY)), \
                'fixture credential leaked to output'
            expected = [('GET', DISCOVERY, True)]
            if dispatch is not None:
                expected.append((*dispatch, True))
            # Do not echo arbitrary request paths or subprocess diagnostics on failure.
            label = (args[0], remote_config['type'])
            assert requests == expected, (label, 'unexpected dispatch or proxy authorization')
            if dispatch is None:
                assert result.returncode != 0 and not result.stdout.strip() and result.stderr.strip(), label
            else:
                assert result.returncode == 0, (label, result.returncode)
            return result.stdout

        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            # Both types are registered; only the advertised type changes, not the route.
            remote_config['type'] = 'xai'
            run(ask)
            run(models)
            remote_config['type'] = PROVIDER
            assert run(ask, dispatch=('POST', CHAT)).strip() == REPLY, 'missing delegated reply'
            rows = json.loads(run(models, dispatch=('GET', MODELS)))
            assert [row['id'] for row in rows] == [MODEL], 'wrong delegated model list'
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with tempfile.TemporaryDirectory(prefix='a34-typechecks-') as directory:
        check(sys.argv[1], Path(directory).resolve())
    print('OK: incompatible discovery type blocks delegated inference and model discovery')
