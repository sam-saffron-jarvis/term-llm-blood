#!/usr/bin/env python3
"""Bound Grok policy, terminal failures, and tool approval on real loopback HTTP."""

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
from opencode_fixture import rcall, resp


MODEL = 'grok-4.6'
OTHER = 'grok-4.6-other'
TOKEN = 'synthetic-b8h-controls-token'
PRIVATE = 'synthetic-b8h-unpublished-peer-detail'
PROMPT = 'Check the synthetic Grok binding.'
REPLY = 'Synthetic Grok binding confirmed.'
MOUNT = '/fixture/controls/nested-grok/'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
CATALOG = ('GET', MOUNT + 'models')
RESPONSES = ('POST', MOUNT + 'responses')


def json_reply(doc, status=200, headers=None):
    return status, 'application/json', json.dumps(doc).encode(), headers or {}


def stream(events, *, complete=True):
    data = b''.join(f'data: {json.dumps(event)}\n\n'.encode() for event in events)
    if complete:
        data += b'data: [DONE]\n\n'
    return 200, 'text/event-stream', data, {}


def exercise(binary, root, server):
    env = {'TERM': 'dumb', 'NO_COLOR': '1', 'LC_ALL': 'C.UTF-8', 'TERM_LLM_SKIP_UPDATE_CHECK': '1'}
    for key in ('PATH', 'HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        directory = root / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    exe = Path(env['PATH']) / 'term-llm'
    shutil.copy2(binary, exe)  # No SDK sibling or system commands on PATH.
    work = root / 'work'
    work.mkdir(mode=0o700)
    config = root / 'config.yaml'
    config.touch(mode=0o600)
    origin = f'http://127.0.0.1:{server.server_port}'
    # Unknown requests (including CONNECT) are recorded and rejected, never forwarded.
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env[key] = env[key.lower()] = origin
    env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
    env['OPENCODE_CATALOG_BASE_URL'] = origin + '/unexpected-public-catalog'
    private = {'error': {'message': f'{PRIVATE} {TOKEN}'}}
    success = stream(resp(REPLY))

    def ask(label, trace, *, enabled=True, local=MODEL, remote=MODEL, kind='grok', profile='grok',
            role=None, tools='none', replies=None, discovery_error=None, error=None):
        config.write_text(f'''default_provider: grok
provider_discovery: config
providers:
  grok:
    enabled: {str(enabled).lower()}
    base_url: {origin}/blocked-local
    api_key: synthetic-disabled-direct-key
    headers:
      X-Fixture-Direct: local-only
    model: {MODEL}
    allowed_models: [{local}]
proxy:
  url: "{origin}"
  token: "{TOKEN}"
  providers: [grok]
''', encoding='utf-8')
        if role is not None:
            with config.open('a', encoding='utf-8') as out:
                out.write(f'''agents:
  preferences:
    developer:
      allowed_models: ["grok:{role}"]
''')
        server.requests.clear()
        server.discovery = discovery_error or json_reply({'revision': 1, 'providers': [{
            'id': 'grok', 'family': 'inference',
            'routes': [{'name': 'fixture-grok', 'profile': profile, 'local_prefix': MOUNT,
                        'websocket': False}],
            'config': {'type': kind, 'allowed_models': [remote]},
        }]})
        # Reply successfully to unexpected inference retries, so a retry cannot
        # hide behind the original error and the assertion does not need a long timeout.
        server.replies = deque(replies if replies is not None else (success,))
        server.backup = success
        result = subprocess.run(
            [exe, '--config', config, 'ask', '--text', '--no-spinner', '--no-session', '--no-search',
             '--approval', 'prompt', '--tools', tools, '--skills', 'none', '-p', f'grok:{MODEL}',
             *(['@developer'] if role is not None else []), PROMPT],
            cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=5,
        )
        output = result.stdout + result.stderr
        assert TOKEN not in output and PRIVATE not in output, (label, 'private peer data escaped')
        assert 'provider sdk adapter' not in output.lower(), (label, 'unexpected SDK fallback')
        observed = [operation for operation, _, _ in server.requests]
        permitted = [trace]
        if RESPONSES in trace:
            # Plain Go uses discovery then inference. Allow a future checked
            # availability lookup on that same binding, not retry or rerouting.
            permitted.append((DISCOVERY, CATALOG, *trace[1:]))
        assert observed in [list(case) for case in permitted], (label, observed, output)
        bodies = []
        for (method, path), authorized, raw in server.requests:
            assert authorized, (label, method, path, 'missing exact proxy bearer')
            assert TOKEN.encode() not in raw, (label, 'credential in request body')
            if method == 'GET':
                assert not raw, (label, 'unexpected GET body')
            else:
                body = json.loads(raw)
                assert body['model'] == MODEL and body['stream'] is True, (label, body)
                assert isinstance(body.get('input'), list) and PROMPT in raw.decode(), (label, body)
                assert body.get('store') is False, (label, body)
                bodies.append(body)
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, output)
        else:
            assert result.returncode != 0 and REPLY not in output, (label, output)
            assert result.stderr.strip() and error.lower() in output.lower(), (label, output)
        return bodies

    mounted = (DISCOVERY, RESPONSES)
    ask('disabled Grok provider', (), enabled=False, error='disabled')
    ask('provider model denied locally', (), local=OTHER, error='allowed_models')
    ask('agent model denied locally', (), role=OTHER, error='allowed_models')
    ask('provider model denied in discovery', (DISCOVERY,), remote=OTHER, error='allowed_models')
    ask('discovery profile contradicts Grok binding', (DISCOVERY,), profile='openai', error='route')
    ask('discovery config.type contradicts Grok binding', (DISCOVERY,), kind='xai', error='type')
    ask('same locally and remotely allowed Grok model succeeds', mounted, role=MODEL)

    ask('discovery 401 must not retry or refresh local auth', (DISCOVERY,),
        discovery_error=json_reply(private, 401), error='401')
    for status in (401, 429):
        ask(f'inference {status} must not retry or switch routes', mounted,
            replies=[json_reply(private, status, {'Retry-After': '0'})], error=str(status))
    ask('mounted inference redirect must not be followed', mounted,
        replies=[json_reply(private, 307, {'Location': origin + '/alternate/responses'})], error='307')
    ask('unterminated stream must not replay', mounted,
        replies=[stream(resp('Incomplete output.')[:1], complete=False)], error='')
    for event in ({'type': 'response.failed', 'response': {'status': 'failed', 'error': {
                     'code': 'model_not_found', 'message': PRIVATE}}},
                  {'type': 'response.incomplete', 'response': {'status': 'incomplete',
                     'incomplete_details': {'reason': 'max_output_tokens'}}},
                  {'type': 'response.completed', 'response': {'status': 'completed', 'error': private['error']}}):
        ask('terminal model error does not switch routes', mounted,
            replies=[stream([event])], error='not retried')
    ask('same binding succeeds with a complete stream', mounted)

    target = work / 'approval-note.txt'
    original = b'Keep this disposable file unchanged.\n'
    target.write_bytes(original)
    before = target.stat().st_mtime_ns
    ident = 'call_b8h_write_approval'
    proposal = stream(rcall('write_file', {'path': target.name, 'content': 'Unapproved write.\n'}, ident=ident))
    unfinished = rcall('write_file', {'path': target.name, 'content': 'unfinished'}, ident=ident)
    unfinished[0]['response']['output'][0]['status'] = 'incomplete'
    ask('incomplete item cannot dispatch a tool', mounted, tools='write_file',
        replies=[stream(unfinished)], error='not retried')
    mixed = [{'type': 'response.refusal.delta', 'delta': 'Declined.'},
             *rcall('write_file', {'path': target.name, 'content': 'refusal'}, ident=ident)]
    ask('refusal cannot dispatch a mixed tool batch', mounted, tools='write_file',
        replies=[stream(mixed)], error='not retried')
    disabled, = ask('disabled tools cannot run a provider-supplied write', mounted,
                    replies=[proposal], error='tools are disabled')
    assert not disabled.get('tools')
    first, follow = ask('configured write tool still requires interactive approval', (*mounted, RESPONSES),
                        tools='write_file', replies=[proposal, success])
    assert any(tool.get('name') == 'write_file' for tool in first['tools'])
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert receipt['call_id'] == ident and 'interactive approval required' in receipt['output'].lower(), receipt
    assert (target.read_bytes(), target.stat().st_mtime_ns) == (original, before)


def check(binary):
    class Peer(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def answer(self):
            operation = self.command, self.path
            size = int(self.headers.get('Content-Length', '0'))
            raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b''
            authorized = (self.headers.get_all('Authorization') == [f'Bearer {TOKEN}'] and
                          not any(k in self.headers for k in ('X-Fixture-Direct', 'Cookie', 'X-Api-Key')))
            self.server.requests.append((operation, authorized, raw))
            if not authorized:
                reply = json_reply({}, 401)
            elif operation == DISCOVERY:
                reply = self.server.discovery
            elif operation == CATALOG:
                reply = json_reply({'data': [{'id': MODEL, 'api_backend': 'responses'}]})
            elif operation == RESPONSES:
                reply = self.server.replies.popleft() if self.server.replies else self.server.backup
            else:
                reply = json_reply({}, 404)
            status, mime, payload, headers = reply
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(payload)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != 'HEAD':
                try:
                    self.wfile.write(payload)
                except ConnectionError:
                    pass

        do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = answer

    with tempfile.TemporaryDirectory(prefix='b8h-controls-', dir='/tmp') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Peer) as server:
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            exercise(binary, Path(tmp), server)
        finally:
            server.shutdown()
            thread.join(timeout=3)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: bound Grok model policy, no native replay or reroute, and explicit tool approval')
