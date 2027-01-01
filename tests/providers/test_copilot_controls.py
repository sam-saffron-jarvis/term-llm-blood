#!/usr/bin/env python3
"""Scoped Copilot admission, discovery/catalog failure and tool policy over loopback."""

from collections import deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from opencode_fixture import answer, call
from test_model_switch_guardian import Chat


MODEL = 'gpt-4.1'
OTHER = 'controls-other'
BARE = 'controls-effort'
SELECTOR = BARE + '-high'
TOKEN = 'synthetic-controls-bearer'
DIRECT_KEY = 'synthetic-controls-direct-trap'
PRIVATE = 'synthetic-controls-private-error'
PROMPT = 'Check the scoped Copilot fixture.'
REPLY = 'Scoped Copilot fixture replied.'
MOUNT = '/fixture/controls/nested-copilot/'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
CATALOG = ('GET', MOUNT + 'models')
CHAT = ('POST', MOUNT + 'chat/completions')
BOUND = (DISCOVERY, CATALOG, CHAT)


def json_reply(doc, status=200, headers=None):
    return status, 'application/json', json.dumps(doc).encode(), headers or {}


def sse(events):
    return 200, 'text/event-stream', b''.join(
        b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events
    ) + b'data: [DONE]\n\n', {}


def model_row(model=MODEL, **overrides):
    return dict(id=model, model_picker_enabled=True, vendor='OpenAI',
                capabilities={'type': 'chat'}, supported_endpoints=['/chat/completions']) | overrides


def discovery(allowed, *, profile='copilot', kind='copilot'):
    return {'revision': 1, 'providers': [{
        'id': 'copilot', 'family': 'inference',
        'routes': [{'name': 'fixture-copilot', 'profile': profile, 'local_prefix': MOUNT,
                    'websocket': False}],
        'config': {'type': kind, 'allowed_models': list(allowed)},
    }]}


class Peer(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def respond(self):
        operation = self.command, self.path
        size = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b''
        authorized = (self.headers.get_all('Authorization') == [f'Bearer {TOKEN}'] and
                      not any(k in self.headers for k in ('Cookie', 'X-Api-Key', 'Proxy-Authorization', 'X-Fixture-Direct')))
        self.server.trace.append((operation, authorized, raw))
        if not authorized:
            reply = json_reply({}, 401)
        elif operation == DISCOVERY:
            reply = self.server.discovery_reply
        elif operation == CATALOG:
            reply = self.server.catalog_reply
        elif operation == CHAT:
            # A replay would receive a valid answer, making it observable even if
            # a regression swallows the original failed request.
            reply = self.server.replies.popleft() if self.server.replies else sse(answer(REPLY))
        else:
            # Reject CONNECT, absolute-form requests, local direct or alternate
            # routes and public catalog I/O. Never forward a request.
            reply = json_reply({}, 404)
        status, mime, data, headers = reply
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass

    do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = respond


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        thread.join(timeout=2)


class Controls:
    def __init__(self, binary, root, server):
        self.env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('PATH', 'HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)
        self.exe = Path(self.env['PATH']) / 'term-llm'
        assert not list(self.exe.parent.iterdir())
        shutil.copy2(binary, self.exe)
        self.work = root / 'work'
        self.work.mkdir(mode=0o700)
        self.config = Path(self.env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        self.config.parent.mkdir(mode=0o700)
        self.config.touch(mode=0o600)
        self.server = server
        self.origin = f'http://127.0.0.1:{server.server_port}'
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.origin
        self.env['NO_PROXY'] = self.env['no_proxy'] = '127.0.0.1'
        self.env['OPENCODE_CATALOG_BASE_URL'] = self.origin + '/unexpected-public-catalog'

    def setup(self, *, enabled=True, model=MODEL, local=None, remote=None, role=None,
              profile='copilot', kind='copilot', discovery_reply=None, catalog_reply=None, replies=()):
        local = (model,) if local is None else local
        remote = (model,) if remote is None else remote
        contents = f'''default_provider: copilot
provider_discovery: config
providers:
  copilot:
    enabled: {str(enabled).lower()}
    model: {model}
    base_url: "{self.origin}/direct-trap"
    api_key: "{DIRECT_KEY}"
    headers:
      X-Fixture-Direct: never-forward
    allowed_models: {json.dumps(local)}
proxy:
  url: "{self.origin}"
  token: "{TOKEN}"
  providers: [copilot]
'''
        if role is not None:
            allowed = (role,) if isinstance(role, str) else role
            role_models = json.dumps([f'copilot:{entry}' for entry in allowed])
            contents += f'''agents:
  preferences:
    developer:
      allowed_models: {role_models}
'''
        self.config.write_text(contents, encoding='utf-8')
        self.server.trace = []
        self.server.discovery_reply = discovery_reply or json_reply(discovery(remote, profile=profile, kind=kind))
        self.server.catalog_reply = catalog_reply or json_reply({'data': [model_row(model)]})
        self.server.replies = deque(replies)

    def observed(self):
        return tuple(operation for operation, _, _ in self.server.trace)

    def posts(self, label, *traces, wire=MODEL):
        assert self.observed() in traces, (label, self.observed(), traces)
        posts = []
        for operation, authorized, raw in self.server.trace:
            assert authorized, (label, operation, 'proxy bearer/scope mismatch')
            assert TOKEN.encode() not in raw and DIRECT_KEY.encode() not in raw, (label, operation, 'secret in payload')
            if operation[0] == 'GET':
                assert not raw, (label, operation, 'unexpected GET body')
            else:
                body = json.loads(raw)
                assert body['model'] == wire and body['stream'] is True, (label, body)
                assert isinstance(body['messages'], list) and 'input' not in body, (label, body)
                posts.append(body)
        return posts

    def ask(self, label, trace, *, model=MODEL, wire=None, error=None, tools='none', role=None,
            extra_traces=(), **setup):
        self.setup(model=model, role=role, **setup)
        cmd = [self.exe, 'ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
               '--approval', 'prompt', '--tools', tools, '--skills', 'none', '-p', f'copilot:{model}']
        if role is not None:
            cmd.append('@developer')
        result = subprocess.run([*cmd, PROMPT], cwd=self.work, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding='utf-8', timeout=4)
        output = result.stdout + result.stderr
        assert not any(secret in output for secret in (TOKEN, DIRECT_KEY, PRIVATE)), (label, 'peer or bearer data escaped')
        assert 'provider sdk adapter' not in output.lower(), (label, 'unexpected SDK fallback')
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, output)
        else:
            assert result.returncode != 0 and REPLY not in output, (label, output)
            assert result.stderr.strip() and error.lower() in output.lower(), (label, output)
        posts = self.posts(label, trace, *extra_traces, wire=wire or model)
        assert all(PROMPT in json.dumps(body['messages']) for body in posts), label
        return posts


def admission(fx):
    fx.ask('disabled provider before discovery', (), enabled=False, error='disabled')
    fx.ask('provider model denied before discovery', (), local=(OTHER,), error='allowed_models')
    fx.ask('builtin role model denied before discovery', (), role=OTHER, error='allowed_models')
    fx.ask('model denied by discovered mount', (DISCOVERY,), remote=(OTHER,), error='allowed_models')
    fx.ask('identical binding when model is admitted by all policies', BOUND, role=MODEL)

    for denied in ({'model_picker_enabled': False}, {'policy': {'state': 'disabled'}},
                   {'capabilities': {'type': 'embeddings'}}):
        fx.ask(f'ineligible Copilot catalog row {denied}', (DISCOVERY, CATALOG),
               catalog_reply=json_reply({'data': [model_row(**denied), model_row(OTHER)]}), error='')
    fx.ask('eligible row on the same scoped mount', BOUND,
           catalog_reply=json_reply({'data': [model_row(), model_row(OTHER)]}))

    literal, = fx.ask('literal suffixed ID has precedence', BOUND, model=SELECTOR)
    assert not literal.get('reasoning_effort'), literal
    alias = json_reply({'data': [model_row(BARE, capabilities={
        'type': 'chat', 'supports': {'reasoning_effort': ['high']},
    })]})
    fx.ask('catalog rewrite must not widen local model policy', (DISCOVERY, CATALOG),
           model=SELECTOR, remote=(SELECTOR, BARE), catalog_reply=alias, error='allowed_models')
    fx.ask('catalog rewrite must not widen discovered model policy', (DISCOVERY, CATALOG),
           model=SELECTOR, local=(SELECTOR, BARE), catalog_reply=alias, error='allowed_models')
    fx.ask('catalog rewrite must not widen builtin role model policy', (DISCOVERY, CATALOG),
           model=SELECTOR, local=(SELECTOR, BARE), remote=(SELECTOR, BARE), role=SELECTOR,
           catalog_reply=alias, error='allowed_models')
    alias_post, = fx.ask('same rewrite when the wire ID is also admitted', BOUND,
                         model=SELECTOR, wire=BARE, local=(SELECTOR, BARE), remote=(SELECTOR, BARE),
                         role=(SELECTOR, BARE), catalog_reply=alias)
    assert alias_post['reasoning_effort'] == 'high', alias_post


def failures(fx):
    fx.ask('wrong discovery route profile', (DISCOVERY,), profile='openai', error='route')
    fx.ask('wrong discovery provider type', (DISCOVERY,), kind='openai', error='type')
    fx.ask('malformed discovery cannot produce a binding', (DISCOVERY,),
           discovery_reply=json_reply({'providers': {}}), error='discovery')
    fx.ask('malformed catalog cannot select a route', (DISCOVERY, CATALOG),
           catalog_reply=json_reply({'data': {}}), error='catalog')

    private = {'error': {'message': f'{PRIVATE} {TOKEN}'}}
    fx.ask('discovery authorization failure is terminal', (DISCOVERY,),
           discovery_reply=json_reply(private, 401), error='401')
    fx.ask('scoped catalog failure cannot retry or infer', (DISCOVERY, CATALOG),
           catalog_reply=json_reply(private, 503, {'Retry-After': '0'}), error='503')
    fx.ask('scoped catalog redirect cannot rebind the route', (DISCOVERY, CATALOG),
           catalog_reply=json_reply(private, 307, {'Location': fx.origin + '/alternate/models'}), error='307')


def approval(fx):
    target = fx.work / 'keep.txt'
    original = b'Keep this disposable test file unchanged.\n'
    target.write_bytes(original)
    before = target.stat()
    # A valid argument document is not enough to dispatch a tool: require a
    # complete, unrefused batch even for a read which needs no further prompt.
    for reason, refusal in [('length', ''), ('content_filter', ''), ('tool_calls', 'declined')]:
        events = call('read_file', {'path': target.name})
        last = events[-1]['choices'][0]
        last['finish_reason'] = reason
        if refusal:
            last['delta']['refusal'] = refusal
        with watch_effect(target, opens=True) as drain:
            fx.ask('unfinished or refused tool batch', BOUND, tools='read_file', replies=(sse(events),), error='')
            assert not drain(), 'tool opened a file despite an incomplete or refused batch'
    arguments = {'path': target.name, 'content': 'Synthetic unapproved change.\n'}
    ident = 'call_headless_write'
    proposal = sse(call('write_file', arguments, ident=ident))
    disabled, = fx.ask('unsolicited tool with tools disabled', BOUND, replies=(proposal,),
                       error='tools are disabled')
    assert not disabled.get('tools')
    first, continued = fx.ask('headless write still needs approval', (*BOUND, CHAT),
                              tools='write_file', replies=(proposal, sse(answer(REPLY))),
                              extra_traces=((*BOUND, CATALOG, CHAT), (*BOUND, *BOUND)))
    assert sorted(t['function']['name'] for t in first['tools']) == ['manage_workspace', 'write_file']
    tool, = [t for t in first['tools'] if t['function']['name'] == 'write_file']
    assert tool['type'] == 'function' and tool['function']['name'] == 'write_file', tool
    assert continued['messages'][:-2] == first['messages']
    assistant, receipt = continued['messages'][-2:]
    invocation, = assistant['tool_calls']
    assert invocation['id'] == ident and invocation['function']['name'] == 'write_file'
    assert json.loads(invocation['function']['arguments']) == arguments
    assert receipt['role'] == 'tool' and receipt['tool_call_id'] == ident
    assert 'interactive approval required' in receipt['content'].lower(), receipt
    after = target.stat()
    assert target.read_bytes() == original and (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def blocked_switch(fx):
    first = 'Scoped binding is active.'
    second = 'Scoped binding remains active.'
    fx.setup(replies=(sse(answer(first)), sse(answer(second))),
             catalog_reply=json_reply({'data': [model_row(max_prompt_tokens=73000)]}))
    cfg = fx.env | {'TERM': 'xterm-256color'}
    cmd = [str(fx.exe), 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'copilot:' + MODEL]
    # Fork the PTY before starting its server thread. The socket is already bound.
    with Chat(cmd, cfg, fx.work) as tty, serving(fx.server):
        tty.expect('Type a message', idle_model=MODEL, timeout=5)
        tty.send(PROMPT)
        tty.expect(first, idle_model=MODEL, timeout=5)
        tty.expect('/73K', idle_model=MODEL, timeout=3)
        assert fx.observed() == BOUND, fx.observed()
        tty.send('/model copilot:' + OTHER)
        tty.expect('allowed_models', timeout=5)
        assert fx.observed() == BOUND, ('blocked /model caused traffic', fx.observed())
        # A fresh scoped catalog replaces the previous input budget. Only
        # context and output are supplied: reserve at most 20K for output.
        fx.server.catalog_reply = json_reply({'data': [model_row(context_window=110000, max_output_tokens=45000)]})
        tty.send('Confirm the original binding is still selected.')
        tty.expect(second, idle_model=MODEL, timeout=5)
        tty.expect('/90K', idle_model=MODEL, timeout=3)
        tty.quit()
    _, continuation = fx.posts('denied switch preserved original selection', (*BOUND, *BOUND),
                               (*BOUND, DISCOVERY, CHAT))
    messages = json.dumps(continuation['messages'])
    assert PROMPT in messages and first in messages and OTHER not in messages


def main(binary):
    with tempfile.TemporaryDirectory(prefix='ctl-') as temp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Peer) as server:
        fx = Controls(binary, Path(temp), server)
        with serving(server):
            admission(fx)
            failures(fx)
            approval(fx)
        blocked_switch(fx)
        assert list(fx.exe.parent.iterdir()) == [fx.exe] and not fx.exe.samefile(binary)
    print('OK: standalone scoped Copilot rejects inadmissible models, unsafe discovery/catalog and writes without approval')


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    main(Path(sys.argv[1]).resolve(strict=True))
