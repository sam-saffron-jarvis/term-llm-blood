#!/usr/bin/env python3
"""Terminal failures and unchanged tool policy on a real delegated OpenCode Go route."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, rcall, resp
from test_model_switch_guardian import Chat, START, VERDICT


MODEL = 'fixture-confirmation-44'
UNLISTED = 'fixture-other-44'
PROMPT = 'Check the synthetic delegated confirmation.'
REPLY = 'The synthetic delegated confirmation completed.'
DIRECT_KEY = 'synthetic-direct-key-unused'
HEADER_VALUE = 'synthetic-scoped-header'
PRIVATE_ERROR = 'synthetic-private-peer-diagnostic'
REVIEWER_MODEL = 'fixture-reviewer'
REVIEWER_KEY = 'synthetic-reviewer-key'
CALL_ID = 'call_confirm'
SDK_ERROR = 'could not launch the provider SDK adapter'
DISCOVER = ('GET', '/_proxy/client/v2/providers')
SCOPED = ('GET', '/fixture/oc/models')
PUBLIC = ('GET', '/metadata/api.json')
INFER = ('POST', '/fixture/oc/responses')
REVIEW = ('POST', '/v1/chat/completions')


def json_bytes(doc):
    return json.dumps(doc).encode('utf-8')


class Catalog:
    def __init__(self):
        self.requests = []
        self.status = 200
        self.body = b''
        self.location = None
        self.hold = None

    @contextmanager
    def listen(self):
        catalog = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 2

            def log_message(self, *_):
                pass

            def serve_fixture(self):
                length = int(self.headers.get('Content-Length', 0))
                catalog.requests.append((self.command, self.path,
                                         {k.lower(): v for k, v in self.headers.items()},
                                         self.rfile.read(length) if length else b''))
                good = (self.command, self.path) == PUBLIC
                body = catalog.body if good else b'{}'
                if good and catalog.hold:
                    arrived, release = catalog.hold
                    arrived.set()
                    release.wait(timeout=7)
                    return
                self.send_response(catalog.status if good else 403)
                if good and catalog.location:
                    self.send_header('Location', catalog.location)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            # Non-forwarding sink for all requests outside of the test origins.
            do_GET = do_CONNECT = do_POST = serve_fixture

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            self.origin = f'http://127.0.0.1:{server.server_port}'
            worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                yield self
            finally:
                server.shutdown()
                worker.join(timeout=3)

    def metadata(self):
        # Endpoint can select a protocol, but this decoy must never receive any
        # operation beyond the anonymous public catalog GET. Different npm
        # values ensure we are testing Go's endpoint precedence, not prefixes.
        return json_bytes({'opencode-go': {'npm': '@ai-sdk/google', 'models': {
            MODEL: {'id': MODEL, 'provider': {'endpoint': self.origin + '/decoy/responses',
                                              'npm': '@ai-sdk/openai-compatible'}},
        }}})


def configure(f, *, allowed=(MODEL,), enabled=True, agent_allowed=None, guardian=False):
    cfg = f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    enabled: {str(enabled).lower()}
    model: {MODEL}
    base_url: "{f.url}/v1"
    api_key: "{DIRECT_KEY}"
    allowed_models: {json.dumps(allowed)}
    headers:
      X-Fixture-Scoped: {HEADER_VALUE}
'''
    if guardian:
        cfg += f'''  reviewer:
    type: openai_compatible
    model: {REVIEWER_MODEL}
    base_url: "{f.url}/v1"
    api_key: "{REVIEWER_KEY}"
'''
    cfg += f'''proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
'''
    if agent_allowed is not None:
        cfg += f'''agents:
  preferences:
    developer:
      allowed_models: {json.dumps(['opencode-go:' + model for model in agent_allowed])}
'''
    if guardian:
        cfg += f'''guardian:
  provider: reviewer
  model: {REVIEWER_MODEL}
  timeout_seconds: 5
'''
    f.config.write_text(cfg, encoding='utf-8')
    f.config.chmod(0o600)


def prepare(f, public, turns):
    f.requests.clear()
    f.posts.clear()
    public.requests.clear()
    backup = resp(REPLY)
    f.turns[:] = [*turns, backup]
    return backup


def trace(f, public, private, *, metadata=False):
    assert [(r['method'], r['path']) for r in f.requests] == list(private), f.requests
    assert [(m, p) for m, p, _, _ in public.requests] == ([PUBLIC] if metadata else [])
    for _, _, headers, body in public.requests:
        assert not body and not {'authorization', 'proxy-authorization', 'x-api-key',
                                 'x-goog-api-key', 'session_id', 'x-fixture-scoped'} & headers.keys()
        assert not any(k.startswith(('x-opencode-', 'x-term-llm-proxy')) for k in headers)
        assert all(n not in json.dumps(headers) for n in (f.token, DIRECT_KEY, HEADER_VALUE, PROMPT))
    for request in f.requests:
        headers = request['headers']
        key = REVIEWER_KEY if request['path'] == REVIEW[1] else f.token
        assert headers.get('authorization') == 'Bearer ' + key, (request['path'], headers)
        assert all(n not in json.dumps(request['body']) for n in (f.token, DIRECT_KEY, REVIEWER_KEY))
        if request['method'] == 'GET':
            assert request['body'] is None
        elif request['path'] == INFER[1]:
            body = request['body']
            assert body['model'] == MODEL and body['stream'] is True
            assert body['store'] is False and 'input' in body and 'messages' not in body
    # Only continuations may generate a second POST, and their attribution
    # must not drift to another session when local policy returns a denial.
    posts = [r for r in f.posts if r['path'] == INFER[1]]
    if posts:
        sid = posts[0]['headers'].get('x-opencode-session')
        assert sid and all(r['headers'].get('x-opencode-session') == sid for r in posts)


def ask(f, public, label, private, *, metadata=False, turns=(), consumed=0,
        error=None, tools='none', agent=False):
    backup = prepare(f, public, turns)
    args = [f.binary, 'ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
            '--approval', 'prompt', '--skills', 'none', '--tools', tools,
            '-p', 'opencode-go:' + MODEL, *(['@developer'] if agent else []), PROMPT]
    result = subprocess.run(args, cwd=f.root, env=f.env, text=True, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=5)
    out = result.stdout + result.stderr
    assert all(n not in out for n in (f.token, DIRECT_KEY, HEADER_VALUE, PRIVATE_ERROR, SDK_ERROR)), label
    try:
        trace(f, public, private, metadata=metadata)
    except AssertionError as e:
        raise AssertionError(label, result, *e.args) from e
    assert f.turns == [*turns[consumed:], backup], (label, 'unexpected number of model turns')
    if error is None:
        assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
    else:
        assert result.returncode != 0 and REPLY not in out, (label, result)
        assert not error or error.lower() in out.lower(), (label, result)
    return [r['body'] for r in f.posts]


def authority(f, public):
    f.catalog = {'data': [{'id': MODEL}]}
    configure(f, enabled=False)
    ask(f, public, 'disabled before any I/O', (), error='disabled')
    configure(f, allowed=(UNLISTED,))
    ask(f, public, 'provider model denial before any I/O', (), error='allowed_models')
    configure(f, agent_allowed=(UNLISTED,))
    ask(f, public, 'agent model denial before any I/O', (), error='allowed_models', agent=True)
    configure(f)

    # Reject malformed catalog configuration before any network dispatch. The
    # diagnostic must not print the bad value, even for inline URL credentials.
    base = f.env['OPENCODE_CATALOG_BASE_URL']
    for invalid in (base + '?' + PRIVATE_ERROR, base + '#' + PRIVATE_ERROR,
                    base.replace('http://', 'http://' + PRIVATE_ERROR + '@')):
        f.env['OPENCODE_CATALOG_BASE_URL'] = invalid
        ask(f, public, 'invalid public root rejected at startup', (), error='catalog')
    f.env['OPENCODE_CATALOG_BASE_URL'] = base

    f.discovery_status = 403
    ask(f, public, 'refused discovery is terminal', (DISCOVER,), error='')
    f.discovery_status = 200
    discovery, f.discovery = f.discovery, {'revision': 12, 'providers': []}
    ask(f, public, 'v2 discovery must delegate the requested provider', (DISCOVER,), error='')
    f.discovery = discovery
    f.discovery['providers'][0]['config'] = {'type': 'opencode-go', 'allowed_models': [UNLISTED]}
    ask(f, public, 'discovery model denial precedes scoped and public lookups',
        (DISCOVER,), error='allowed_models')
    f.discovery['providers'][0]['config']['allowed_models'] = [MODEL]

    f.catalog_status = 403
    ask(f, public, 'refused scoped availability is terminal', (DISCOVER, SCOPED), error='')
    f.catalog_status = 200
    f.catalog = {'data': {'diagnostic': PRIVATE_ERROR}}
    ask(f, public, 'malformed scoped availability is terminal', (DISCOVER, SCOPED), error='')
    f.catalog = {'data': [{'id': UNLISTED}]}
    ask(f, public, 'public-only model cannot become available', (DISCOVER, SCOPED), error='')

    # Same model selection, public metadata and configuration. Only the scoped
    # grant changes, allowing the authorized endpoint to receive the prompt.
    f.catalog = {'data': [{'id': MODEL}]}
    body, = ask(f, public, 'identical selection with scoped grant', (DISCOVER, SCOPED, INFER),
                metadata=True, turns=[resp(REPLY)], consumed=1)
    assert PROMPT in json.dumps(body)


def errors(f, public):
    allowed = (DISCOVER, SCOPED, INFER)
    error_doc = {'error': {'message': f'{PRIVATE_ERROR} {f.token}'}}
    public.status, public.body = 503, json_bytes(error_doc)
    ask(f, public, 'public HTTP failure does not downgrade or retry', (DISCOVER, SCOPED),
        metadata=True, error='')
    public.status, public.location = 302, f'{f.url}/v1/models'
    ask(f, public, 'public fetch does not follow redirects', (DISCOVER, SCOPED),
        metadata=True, error='')
    public.location = None
    public.status, public.body = 200, b'{not JSON ' + PRIVATE_ERROR.encode() + b'}'
    ask(f, public, 'public parse failure does not downgrade or retry', (DISCOVER, SCOPED),
        metadata=True, error='')
    public.body = public.metadata()

    throttled = (429, 'application/json', json_bytes(error_doc))
    ask(f, public, 'delegated POST 429 does not retry or switch', allowed, metadata=True,
        turns=[throttled], consumed=1, error='429')
    first_event = b'data: ' + json_bytes(resp('Partial synthetic response.')[0]) + b'\n\n'
    truncated = (200, 'text/event-stream', first_event)
    ask(f, public, 'truncated delegated SSE does not retry or switch', allowed, metadata=True,
        turns=[truncated], consumed=1, error='')
    ask(f, public, 'identical request with complete SSE succeeds', allowed, metadata=True,
        turns=[resp(REPLY)], consumed=1)


def interrupt_metadata(f, public):
    backup = prepare(f, public, [])
    arrived, release = public.hold = threading.Event(), threading.Event()
    proc = subprocess.Popen([f.binary, 'ask', '--text', '--no-session', '--no-search', '--tools', 'none',
                             '-p', 'opencode-go:' + MODEL, PROMPT], cwd=f.root, env=f.env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert arrived.wait(timeout=3), 'metadata lookup did not begin'
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=3)
        assert proc.returncode == 0 and not out and not err, (proc.returncode, out, err)
        trace(f, public, (DISCOVER, SCOPED), metadata=True)
        assert f.turns == [backup]
    finally:
        release.set()
        public.hold = None
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


def approvals(f, public):
    target = f.root / 'untouched.txt'
    target.write_text('Keep this disposable file unchanged.\n', encoding='utf-8')
    original = target.read_bytes(), target.stat().st_mtime_ns
    proposal = rcall('write_file', {'path': target.name, 'content': 'Unexpected synthetic write.\n'},
                     ident=CALL_ID)
    allowed = (DISCOVER, SCOPED, INFER)
    disabled, = ask(f, public, 'provider output cannot enable disabled tools', allowed,
                    metadata=True, turns=[proposal], consumed=1, error='tools are disabled')
    assert not disabled.get('tools')
    offered, follow = ask(f, public, 'noninteractive write requires explicit approval',
                          (*allowed, INFER), metadata=True, turns=[proposal, resp(REPLY)],
                          consumed=2, tools='write_file')
    assert any(t['name'] == 'write_file' for t in offered['tools'])
    receipt, = [i for i in follow['input'] if i.get('type') == 'function_call_output']
    assert receipt['call_id'] == CALL_ID and 'interactive approval required' in receipt['output'].lower()
    assert (target.read_bytes(), target.stat().st_mtime_ns) == original

    configure(f, guardian=True)
    backup = prepare(f, public, [proposal, answer(json.dumps(VERDICT)), resp(REPLY)])
    args = [str(f.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', 'opencode-go:' + MODEL]
    with Chat(args, dict(f.env, TERM='xterm-256color'), f.root) as chat:
        chat.expect('Type a message', idle_model=MODEL, timeout=5)
        chat.send(PROMPT)
        chat.expect(REPLY, idle_model=MODEL, timeout=8)
        chat.quit()
        output = chat.output.decode('utf-8', errors='replace')
        assert all(n not in output for n in (f.token, DIRECT_KEY, REVIEWER_KEY, PRIVATE_ERROR, SDK_ERROR))
    trace(f, public, (*allowed, REVIEW, INFER), metadata=True)
    assert f.turns == [backup] and (target.read_bytes(), target.stat().st_mtime_ns) == original
    review, follow = (r['body'] for r in f.posts[1:])
    assert review['model'] == REVIEWER_MODEL and not review.get('tools')
    assert START in json.dumps(review['messages']) and START not in json.dumps(follow['input'])
    receipt, = [i for i in follow['input'] if i.get('type') == 'function_call_output']
    assert receipt['call_id'] == CALL_ID
    assert receipt['output'].startswith('Error [PERMISSION_DENIED]: guardian denied this action:'), receipt


def check(binary):
    with OC(binary) as f, Catalog().listen() as public:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata///')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            f.env[key] = f.env[key.lower()] = public.origin
        f.env['NO_PROXY'] = f.env['no_proxy'] = '127.0.0.1'
        public.body = public.metadata()
        authority(f, public)
        errors(f, public)
        interrupt_metadata(f, public)
        approvals(f, public)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: delegated OpenCode Go scoped grants, terminal errors and tool approvals')
