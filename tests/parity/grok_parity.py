#!/usr/bin/env python3
"""Scoped Grok differential: grok_parity.py ABS_BINARY go|previous|current.

Run the same ordinary ask through a disposable v2 proxy with each executable
copied alone. Compare the request, streamed text and final answer, not the
bytes of generated headers or a real Grok service.
"""

import argparse
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

sys.dont_write_bytecode = True
from test_model_switch_guardian import Chat
from test_grok_journey import GrokJourney, egress_sink, journey
from test_grok_shared import SharedFixture


DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-proxy-token-fixture'
MODEL = 'grok-4.6'
PROMPT = 'Check the scoped Grok loopback journey.'
DELTAS = ('Scoped Grok ', 'loopback verified.')
ANSWER = ''.join(DELTAS)
SDK_ERROR = {'event': 'error', 'message': 'could not launch the provider SDK adapter'}


def sse():
    # The terminal event contains no answer; both output deltas must be consumed.
    items = [dict(type='response.output_text.delta', item_id='msg', output_index=0,
                  content_index=0, delta=delta) for delta in DELTAS]
    items.append(dict(type='response.completed', response=dict(
        id='resp', object='response', status='completed', output=[],
        usage=dict(input_tokens=17, output_tokens=5, total_tokens=22))))
    return (''.join(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n" for item in items)
            + 'data: [DONE]\n\n').encode('utf-8')


@contextmanager
def scoped_proxy(allowed):
    mount = '/custom/grok-' + secrets.token_hex(6)
    discovery = {'revision': 1, 'providers': [{
        'id': 'grok', 'family': 'inference', 'routes': [{
            'name': 'grok', 'profile': 'grok', 'local_prefix': mount + '/', 'websocket': False,
        }], 'config': {'allowed_models': allowed},
    }]}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_args):
            pass

        def reply(self, body=None):
            headers = {key.lower(): value for key, value in self.headers.items()}
            requests.append((self.command, self.path, headers, body))
            status, content_type, payload = 404, 'application/json', b'{}'
            if (self.command, self.path) == ('GET', DISCOVERY):
                status, payload = 200, json.dumps(discovery).encode('utf-8')
            elif (self.command, self.path) == ('GET', mount + '/models'):
                status, payload = 200, json.dumps({'data': [{
                    'id': MODEL, 'api_backend': 'responses', 'model_picker_enabled': True,
                    'capabilities': {'type': 'chat'}, 'supported_endpoints': ['/responses'],
                }]}).encode('utf-8')
            elif (self.command, self.path) == ('POST', mount + '/responses'):
                if isinstance(body, dict) and body.get('model') == MODEL and body.get('stream') is True:
                    status, content_type, payload = 200, 'text/event-stream', sse()
                else:
                    status = 400
            if status == 200 and headers.get('authorization') != 'Bearer ' + TOKEN:
                status, content_type, payload = 401, 'application/json', b'{}'
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.reply()

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
            except (ValueError, OverflowError):
                body = None
            self.reply(body)

        def do_CONNECT(self):
            self.reply()  # Never forward attempted external fallbacks.

    with ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), Handler))
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        stack.callback(thread.join, timeout=3)
        stack.callback(server.shutdown)
        yield f'http://127.0.0.1:{server.server_port}', mount, requests


def ask(binary, url, selector, allowed, *, proxy_selection="providers: [grok]", options=""):
    with tempfile.TemporaryDirectory(prefix='parity-') as directory:
        root = Path(directory)
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        cli = bindir / 'term-llm'
        shutil.copy2(binary, cli)
        assert list(bindir.iterdir()) == [cli] and not cli.is_symlink() and not cli.samefile(binary)
        env = dict(PATH=str(bindir), TERM='dumb', NO_COLOR='1', LANG='C.UTF-8', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1', OPENCODE_CATALOG_BASE_URL=url + '/blocked-public')
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
            store = root / key.lower()
            store.mkdir(mode=0o700)
            env[key] = str(store)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.write_text(f'''default_provider: grok
provider_discovery: config
providers:
  grok:
    model: {MODEL}
    allowed_models: {json.dumps(allowed)}
{options}proxy:
  url: {url}
  token: {TOKEN}
  {proxy_selection}
''', encoding='utf-8')
        config.chmod(0o600)
        workspace = root / 'work'
        workspace.mkdir(mode=0o700)
        return subprocess.run(
            [str(cli), 'ask', '--text', '--no-session', '--skills', 'none', '--no-search',
             '--approval', 'prompt', '-p', 'grok:' + selector, PROMPT],
            env=env, cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12,
        )


def check_sdk(result, trace):
    assert result.returncode == 1 and not result.stdout, result
    assert json.loads(result.stderr) == SDK_ERROR, result.stderr
    assert trace == [], trace


def success(result, trace, url, mount):
    assert result.returncode == 0 and result.stdout.strip() == ANSWER, (result, trace)
    assert [(method, path) for method, path, _, _ in trace] == [
        ('GET', DISCOVERY), ('POST', mount + '/responses'),
    ], trace
    for _, _, headers, _ in trace:
        assert headers.get('authorization') == 'Bearer ' + TOKEN
    assert trace[0][3] is None, trace[0]
    headers, body = trace[1][2:]
    assert headers.get('content-type', '').split(';')[0] == 'application/json', headers
    identity = hashlib.sha256((url + mount + '\0' + TOKEN).encode('utf-8')).hexdigest()[:24]
    expected_headers = {
        'accept': 'text/event-stream',
        'user-agent': 'term-llm',
        'x-authenticateresponse': 'authenticate-response',
        'x-grok-client-identifier': 'term-llm',
        'x-grok-client-mode': 'headless',
        'x-grok-client-version': '1.0.13',
        'x-grok-model-override': MODEL,
        'x-grok-user-id': 'proxy-' + identity,
        'x-xai-token-auth': 'xai-grok-cli',
    }
    assert {key: headers.get(key) for key in expected_headers} == expected_headers, headers
    assert uuid.UUID(headers['x-grok-req-id']).version == 4, headers
    # The generators differ; require the actual per-call values to agree on
    # the wire without comparing independently generated Go and Blood IDs.
    session = headers['x-grok-session-id']
    assert 0 < len(session) <= 256 and all('!' <= ch <= '~' for ch in session), session
    assert headers.get('x-grok-conv-id') == session, headers
    assert body == {
        'model': MODEL,
        'instructions': 'You are a helpful assistant.',
        'input': [{'type': 'message', 'role': 'user', 'content': PROMPT}],
        'text': {'verbosity': 'low'},
        'include': ['reasoning.encrypted_content'],
        'prompt_cache_key': session,
        'store': False,
        'stream': True,
    }, body
    assert body['store'] is False and body['stream'] is True, body


def go_read(binary):
    # Same fixture, prompt, actual file and checks as Blood. Go also offers
    # manage_workspace and requires its own explicit one-session consent.
    with egress_sink() as (sink, blocked), GrokJourney() as fx:
        fx.expected_tools = ['manage_workspace', 'read_file']
        fx.configure(binary, sink, tool=True)
        (fx.workspace / 'sample.txt').write_text(f'{fx.inactive_line}\n{fx.witness}\n', encoding='utf-8')
        with Chat(fx.argv(), dict(fx.env, TERM='xterm-256color'), fx.workspace) as tty:
            tty.expect('Allow workspace access?', timeout=5)
            tty.expect('Allow this session', timeout=5)
            assert str(fx.workspace).encode() in tty.output and len(fx.bodies) == 1
            assert os.write(tty.fd, b'2') == 1
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                tty.read(min(deadline, time.monotonic() + 0.05))
                pid, status = os.waitpid(tty.pid, os.WNOHANG)
                if pid:
                    tty.status = status
                    assert os.waitstatus_to_exitcode(status) == 0
                    break
            assert tty.status is not None and fx.parts[-1].encode() in tty.output
            assert ('opaque_' + fx.call_id).encode() not in tty.output
        assert fx.trace == [('GET', DISCOVERY)] + [('POST', fx.mount + 'responses')] * 2
        assert not blocked
        fx.assert_clean()


def candidate_switches(binary):
    with SharedFixture() as fx:
        fx.configure(binary)
        alternate = 'grok-alternate'
        cfg = fx.config.read_text(encoding='utf-8').replace(f'allowed_models: [{MODEL}]', f'''allowed_models: [{MODEL}, {alternate}]
  other:
    type: openai_compatible
    model: local
    base_url: {fx.provider_url}/other/v1
    api_key: synthetic-alternative''')
        fx.config.write_text(cfg, encoding='utf-8')
        args = [str(fx.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'grok:' + MODEL]
        with Chat(args, fx.env, fx.workspace) as tty:
            tty.expect('Type a message', idle_model=MODEL, timeout=5)
            tty.send('/model grok:' + alternate)
            tty.expect('Model: grok:' + alternate, timeout=5)
            tty.send('This model was not bound at startup.')
            tty.expect(SDK_ERROR['message'], timeout=5)
            tty.send('/model other:local')
            tty.expect('Switched model to other:local', timeout=5)
            tty.send('/model grok:' + MODEL)
            tty.expect('provider has no supported native switch route', timeout=5)
            tty.quit()
        assert not fx.trace


def drive(binary, mode):
    allowed = [MODEL]
    with scoped_proxy(allowed) as (url, mount, trace):
        result = ask(binary, url, MODEL, allowed)
        if mode == 'previous':
            check_sdk(result, trace)
            print('OK previous: standalone Grok ask required the SDK before any HTTP')
        else:
            success(result, trace, url, mount)
            print(f'OK {mode}: GET discovery; authorized POST {mount}/responses; '
                  f'model={MODEL}, stream=true, store=false, exact Grok fields and SSE delta answer verified (generated IDs)')
    if mode == 'go':
        go_read(binary)
    if mode == 'current':
        journey(binary, tool=True)
    if mode != 'previous':
        print(f'OK {mode}: authorized read, paired result, opaque reasoning replay and 64000 output clamp')
    if mode == 'current':
        # Version-specific: the current build leaves Grok effort selectors on the SDK path.
        selector = MODEL + '-high'
        allowed = [MODEL, selector]
        with scoped_proxy(allowed) as (url, _, trace):
            check_sdk(ask(binary, url, selector, allowed), trace)
            for selection in ('providers: []', 'direct: [grok]'):
                check_sdk(ask(binary, url, MODEL, allowed, proxy_selection=selection,
                              options=f'    base_url: {url}/direct-trap\n'), trace)
            for option in ('reasoning: high', 'models: [{id: grok-4.6, alias: mapped}]'):
                check_sdk(ask(binary, url, MODEL, allowed, options=f'    {option}\n'), trace)
        candidate_switches(binary)
        print('OK current gaps: effort, proxy exclusions, configured overrides and live switches before HTTP')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('binary must be an absolute path to an existing executable')
    drive(args.binary, args.mode)
