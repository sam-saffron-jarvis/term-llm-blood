#!/usr/bin/env python3
"""Exercise OpenRouter's delegated allowed_models gate with no SDK sibling."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


PROVIDER = 'openrouter'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/openrouter/'
CHAT = MOUNT + 'chat/completions'
TOKEN = 'synthetic-fixture-token-1234'
ALLOWED = 'fixture/allowed'
DENIED = 'fixture/allowed-extra'
PROMPT = 'delegated policy fixture prompt'
REPLY = 'delegated policy admitted'


def check(binary):
    requests = []
    discovery = {'revision': 1, 'providers': [{
        'id': PROVIDER, 'family': 'inference',
        'routes': [{'name': PROVIDER, 'profile': PROVIDER,
                    'local_prefix': MOUNT, 'websocket': False}],
        'config': {'allowed_models': [ALLOWED]},
    }]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, content_type, body):
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            requests.append((self.command, self.path))
            if self.headers.get('Authorization') == f'Bearer {TOKEN}':
                return True
            self.send_error(403)
            return False

        def do_GET(self):
            if self.authorized():
                if self.path == DISCOVERY:
                    self.reply('application/json', json.dumps(discovery).encode())
                else:
                    self.send_error(404)

        def do_POST(self):
            if not self.authorized():
                return
            if self.path != CHAT:
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            if (request.get('model') != ALLOWED or request.get('stream') is not True
                    or {'role': 'user', 'content': PROMPT} not in request.get('messages', [])):
                self.send_error(400)
                return
            chunks = [({'role': 'assistant', 'content': REPLY}, None), ({}, 'stop')]
            events = [dict(id='fixture-chat', object='chat.completion.chunk',
                           model=ALLOWED, choices=[dict(index=0, delta=delta, finish_reason=finish)])
                      for delta, finish in chunks]
            stream = ''.join(f'data: {json.dumps(event)}\n\n' for event in events)
            self.reply('text/event-stream', (stream + 'data: [DONE]\n\n').encode())

        def do_CONNECT(self):
            requests.append((self.command, self.path))
            self.send_error(403)

    with tempfile.TemporaryDirectory(prefix='a33-discoverypolicy-') as temp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(temp)
        exe = shutil.copy2(binary, root / 'term-llm')
        url = f'http://127.0.0.1:{server.server_port}'
        env = dict(TERM='dumb', NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_STATE_HOME', 'XDG_DATA_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        # Route any accidental default-provider request back to the rejecting fixture.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir()
        env['TERM_LLM_CONFIG'] = str(config)

        def ask(model, *, local_allow=None):
            local_policy = f'    allowed_models: [{local_allow}]\n' if local_allow else ''
            config.write_text(
                f'default_provider: {PROVIDER}\nproviders:\n  {PROVIDER}:\n'
                f'    model: {ALLOWED}\n    base_url: {url}/blocked-direct\n'
                f'    api_key: synthetic-direct-key\n{local_policy}'
                f'proxy:\n  url: {url}\n  token: {TOKEN}\n  providers: [{PROVIDER}]\n'
                'sessions:\n  enabled: false\n',
                encoding='utf-8',
            )
            requests.clear()
            result = subprocess.run(
                [exe, 'ask', '--text', '--no-spinner', '--no-search', '--tools', 'none',
                 '-p', f'{PROVIDER}:{model}', PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=20,
            )
            assert TOKEN not in result.stdout + result.stderr, 'fixture token leaked'
            return result

        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            admitted = ask(ALLOWED)
            assert admitted.returncode == 0 and admitted.stdout.strip() == REPLY, admitted
            assert requests == [('GET', DISCOVERY), ('POST', CHAT)], requests

            denied = ask(DENIED)
            assert denied.returncode != 0 and not denied.stdout, denied
            assert 'allowed_models' in denied.stderr.lower(), denied
            assert requests == [('GET', DISCOVERY)], requests

            # Discovery would allow this model; local policy must reject it first.
            local_denied = ask(ALLOWED, local_allow=DENIED)
            assert local_denied.returncode != 0 and not local_denied.stdout, local_denied
            assert 'allowed_models' in local_denied.stderr.lower(), local_denied
            assert not requests, requests
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('OK: delegated OpenRouter honors discovered and local allowed_models without an SDK')
