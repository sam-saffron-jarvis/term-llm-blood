#!/usr/bin/env python3
"""Exercise named direct-provider isolation, terminal errors and approvals over loopback."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, call
from test_scoped_controls import Catalog
from test_copilot_controls import serving


NAME = 'researchlab'
OTHER = 'other-lab'
TOKEN = 'synthetic-b8k-selected-key'
ENV_KEY = 'synthetic-b8k-family-env-key'
CANON_KEY = 'synthetic-b8k-canonical-key'
OTHER_KEY = 'synthetic-b8k-other-key'
PROXY_KEY = 'sk-tlp-' + 'a3b5c7d9' * 8
PRIVATE_ERROR = 'synthetic-b8k-private-peer-error'
PROMPT = 'Check the selected synthetic provider.'
REPLY = 'The selected peer completed the turn.'
GET = ('GET', '/v1/models')
POST = ('POST', '/v1/chat/completions')
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SECRETS = (TOKEN, ENV_KEY, CANON_KEY, OTHER_KEY, PROXY_KEY, PRIVATE_ERROR)


def configure(f, sink, family, model, *, allowed=None, enabled=True, delegated=False,
              explicit_key=True, origin=None, role_models=None, guardian=False):
    if allowed is None:
        allowed = [model]
    f.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
  {NAME}:
    type: {family}
    enabled: {str(enabled).lower()}
    model: {model}
    allowed_models: {json.dumps(allowed)}
    models: [{model}]
    base_url: "{origin or f.url}/v1/"
{f'    api_key: {TOKEN}' if explicit_key else ''}
  {family}:
    type: {family}
    model: {model}
    allowed_models: [{model}]
    base_url: "{sink.origin}/canonical/v1"
    api_key: {CANON_KEY}
  {OTHER}:
    type: {family}
    model: {model}
    allowed_models: [{model}]
    base_url: "{sink.origin}/other/v1"
    api_key: {OTHER_KEY}
''' + (f'''proxy:
  url: "{sink.origin}"
  token: {PROXY_KEY}
  providers: [{NAME}]
''' if delegated else ''), encoding='utf-8')
    with f.config.open('a', encoding='utf-8') as config:
        if role_models is not None:
            config.write(f'''agents:
  preferences:
    developer:
      allowed_models: {json.dumps(role_models)}
''')
        if guardian:
            config.write(f'''guardian:
  provider: {NAME}
  model: disallowed-reviewer-44
''')
    f.config.chmod(0o600)


def invoke(f, sink, args, turns=()):
    f.requests.clear()
    f.posts.clear()
    sink.requests.clear()
    # A second POST would receive a valid reply, not just a "no script" error.
    f.turns[:] = [*turns, answer(REPLY)]
    result = subprocess.run([str(f.binary), *args], cwd=f.root, env=f.env,
                            stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=6)
    assert not any(secret in result.stdout + result.stderr for secret in SECRETS), 'private data in CLI output'
    return result


def ask_args(model, tools, approval='prompt', role=None):
    return ['ask', '--text', '--no-spinner', '--no-session', '--no-search',
            '--skills', 'none', '--approval', approval, '--tools', tools,
            '-p', f'{NAME}:{model}', *([f'@{role}'] if role else []), PROMPT]


def trace(f, sink, label, expected, key):
    paths = [(req['method'], req['path']) for req in f.requests]
    assert paths == list(expected), (label, 'selected peer trace', paths)
    escaped = [(method, path) for method, path, _, _ in sink.requests]
    assert not escaped, (label, 'unexpected public, canonical, other, redirect or external path', escaped)
    for req in f.requests:
        assert req['headers'].get('authorization') == f'Bearer {key}', (label, 'wrong selected key')
        assert not any(secret in json.dumps(req['body']) for secret in SECRETS), (label, 'private data in payload')
        if req['method'] == 'GET':
            assert req['body'] is None, label
        else:
            assert isinstance(req['body'], dict) and req['body']['stream'] is True, label
            assert PROMPT in json.dumps(req['body']), label


def failed(result, label, error):
    output = result.stdout + result.stderr
    assert result.returncode != 0 and REPLY not in output, (label, result)
    assert not error or error.lower() in output.lower(), (label, result)


def ask(f, sink, label, model, expected, *, turns=(), error=None, tools='none',
        key=TOKEN, approval='prompt', role=None):
    result = invoke(f, sink, ask_args(model, tools, approval, role), turns)
    if error is None:
        assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
    else:
        failed(result, label, error)
        if expected:
            assert 'could not launch the provider SDK adapter' not in result.stderr, (label, result)
    trace(f, sink, label, expected, key)
    assert f.turns == [answer(REPLY)], (label, 'missing scripted step or unexpected retry')
    return [req['body'] for req in f.posts]


def list_models(f, sink, model, *, error=None):
    result = invoke(f, sink, ['models', '-p', NAME, '--json'])
    if error is None:
        assert result.returncode == 0, result
        assert [item['id'] for item in json.loads(result.stdout)] == [model], result
    else:
        failed(result, 'live model-listing failure', error)
    trace(f, sink, 'live model listing', [GET], TOKEN)


def redirect_control(f, sink, family, model, normal):
    class RedirectPeer(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *_):
            pass

        def dispatch(self):
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n)) if n else None
            f.requests.append({'method': self.command, 'path': self.path, 'body': body,
                               'headers': {key.lower(): val for key, val in self.headers.items()}})
            operation = self.command, self.path
            if operation == GET:
                status, data = 200, json.dumps({'data': [{'id': model}]}).encode()
            elif operation == POST:
                status, data = 307, b'{}'
            else:
                status, data = 404, b'{}'
            self.send_response(status)
            if status == 307:
                self.send_header('Location', sink.origin + '/alternate/v1/chat/completions')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = dispatch

    with ThreadingHTTPServer(('127.0.0.1', 0), RedirectPeer) as server, serving(server):
        configure(f, sink, family, model, origin=f'http://127.0.0.1:{server.server_port}')
        ask(f, sink, 'HTTP 307 with Location must not replay a POST', model, normal, error='307')


def family_controls(f, sink, family, model):
    family_env = 'OPENCODE_API_KEY' if family == 'opencode-go' else 'ZEN_API_KEY'
    f.env.update(OPENCODE_API_KEY=OTHER_KEY, ZEN_API_KEY=OTHER_KEY, RESEARCHLAB_API_KEY=OTHER_KEY)
    f.env[family_env] = ENV_KEY
    before_post = [GET] if family == 'opencode-go' else []
    normal = [*before_post, POST]
    excluded = 'unlisted-boundary-fixture-44'
    f.catalog = {'data': [{'id': model}, {'id': excluded}]}

    configure(f, sink, family, model)
    (body,) = ask(f, sink, 'explicit profile key wins over environment key', model, normal,
                  turns=[answer(REPLY)])
    assert body['model'] == model and not body.get('reasoning_effort'), body
    list_models(f, sink, model)

    configure(f, sink, family, model, explicit_key=False)
    ask(f, sink, 'family env key is not inherited from another configured profile', model, normal,
        key=ENV_KEY, turns=[answer(REPLY)])

    del f.env[family_env]
    for args in (ask_args(model, 'none'), ['models', '-p', NAME, '--json']):
        result = invoke(f, sink, args)
        failed(result, 'missing family key must not use a sibling or name-specific key', '')
        assert not f.requests and not sink.requests, 'unexpected traffic without a family key'
    f.env[family_env] = ENV_KEY

    configure(f, sink, family, model, enabled=False)
    ask(f, sink, 'disabled selected profile cannot use an enabled sibling', model, [], error='disabled')
    configure(f, sink, family, model, allowed=[excluded])
    ask(f, sink, 'configured models and sibling allowance cannot grant selected model', model, [],
        error='allowed_models')

    configure(f, sink, family, model)
    failure = json.dumps({'error': {'message': f'{PRIVATE_ERROR} {TOKEN}'}}).encode()
    for status, content, payload in (
        (503, 'application/json', failure),
        (200, 'text/event-stream', b'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":null}]}\n\n'),
    ):
        ask(f, sink, 'terminal inference failure', model, normal, turns=[(status, content, payload)],
            error=str(status) if status != 200 else '')
    redirect_control(f, sink, family, model, normal)
    configure(f, sink, family, model)
    ask(f, sink, 'the same selected route still succeeds', model, normal, turns=[answer(REPLY)])

    f.catalog = {'error': {'message': f'{PRIVATE_ERROR} {TOKEN}'}}
    f.catalog_status = 503
    list_models(f, sink, model, error='503')
    if before_post:
        ask(f, sink, 'terminal availability failure cannot infer elsewhere', model, [GET], error='503')
    f.catalog_status = 200
    f.catalog = {'data': [{'id': model}]}

    configure(f, sink, family, model, delegated=True)
    result = invoke(f, sink, ask_args(model, 'none'))
    # SDK-only refusal today, or private discovery followed by refusal against
    # this intentionally denying binding. Never use the configured direct root.
    failed(result, 'delegated profile must not escape to direct', '')
    assert not f.requests, 'delegated selection used the selected profile direct root'
    delegated_trace = [(method, path) for method, path, _, _ in sink.requests]
    assert delegated_trace in ([], [DISCOVERY]), delegated_trace
    for _, _, headers, payload in sink.requests:
        assert headers.get('authorization') == f'Bearer {PROXY_KEY}' and not payload


def effort_and_approval(f, sink):
    family = 'opencode-go'
    pinned = 'deepseek-v4.1-flash'
    configure(f, sink, family, pinned)
    f.catalog = {'data': [{'id': pinned}]}
    (body,) = ask(f, sink, 'pin-looking ID still checks its named live authority', pinned, [GET, POST],
                  turns=[answer(REPLY)])
    assert body['model'] == pinned, body
    wire = 'future-fixture-44'
    model = f'{wire}-high'
    configure(f, sink, family, model)
    f.catalog = {'data': [{'id': model}]}
    (literal,) = ask(f, sink, 'live literal ID retains its suffix', model, [GET, POST], turns=[answer(REPLY)])
    assert literal['model'] == model and not literal.get('reasoning_effort'), literal
    f.catalog = {'data': [{'id': wire}]}
    ask(f, sink, 'effort-stripped wire ID must satisfy the selected allowance', model, [GET],
        error='allowed_models')
    configure(f, sink, family, model, allowed=[model, wire])
    (split,) = ask(f, sink, 'explicitly allowed wire ID accepts effort', model, [GET, POST],
                   turns=[answer(REPLY)])
    assert split['model'] == wire and split.get('reasoning_effort') == 'high', split

    configure(f, sink, family, model, allowed=[model, wire], role_models=[f'{family}:*'])
    ask(f, sink, 'canonical wildcard does not allow the selected profile', model, [],
        error='allowed_models', role='developer')
    configure(f, sink, family, model, allowed=[model, wire], role_models=[f'{NAME}:{model}'])
    ask(f, sink, 'wire ID also needs permission under the exact selected role ceiling', model, [GET],
        error='allowed_models', role='developer')
    role_models = [f'{NAME}:{model}', f'{NAME}:{wire}']
    configure(f, sink, family, model, allowed=[model, wire], role_models=role_models)
    (bound,) = ask(f, sink, 'both exact selected-role IDs are permitted', model, [GET, POST],
                   turns=[answer(REPLY)], role='developer')
    assert bound['model'] == wire and bound.get('reasoning_effort') == 'high', bound

    configure(f, sink, family, model, allowed=[model, wire], guardian=True)
    ask(f, sink, 'named foreground route cannot grant a denied Guardian reviewer', model, [],
        approval='auto', tools='write_file', error='auto approval unavailable')
    configure(f, sink, family, model, allowed=[model, wire])
    target = f.root / 'guarded-note.txt'
    target.write_bytes(b'Keep this disposable file unchanged.\n')
    before = target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_ino
    ident = 'call_b8k_boundary_write'
    proposal = call('write_file', {'path': target.name, 'content': 'Unapproved write.\n'}, ident=ident)
    (disabled,) = ask(f, sink, 'an unsolicited tool call cannot edit', model, [GET, POST],
                      turns=[proposal], error='tools are disabled')
    assert not disabled.get('tools'), disabled
    first, follow = ask(f, sink, 'a named route cannot grant noninteractive file approval', model,
                        [GET, POST, POST], tools='write_file', turns=[proposal, answer(REPLY)])
    assert any(tool['function']['name'] == 'write_file' for tool in first['tools']), first
    receipt = follow['messages'][-1]
    assert receipt['role'] == 'tool' and receipt['tool_call_id'] == ident, receipt
    assert 'interactive approval required' in receipt['content'].lower(), receipt
    assert all(item['model'] == wire and item.get('reasoning_effort') == 'high' for item in (first, follow))
    assert (target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_ino) == before


def isolated(f, sink, source):
    assert list(f.binary.parent.iterdir()) == [f.binary]
    assert not f.binary.is_symlink() and not f.binary.samefile(source)
    f.binary.parent.chmod(0o700)
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=sink.origin + '/metadata',
                 ZEN_API_KEY=ENV_KEY, OPENCODE_API_KEY=ENV_KEY)
    for proxy in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        f.env[proxy] = f.env[proxy.lower()] = sink.origin  # Synthetic non-forwarding proxy.
    f.env['NO_PROXY'] = f.env['no_proxy'] = '127.0.0.1'


def main():
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        raise SystemExit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve()
    for family, model in (('zen', 'deepseek-v4-flash'), ('opencode-go', 'future-fixture-44')):
        with Catalog().listen() as sink, OC(source) as f:
            isolated(f, sink, source)
            family_controls(f, sink, family, model)
            if family == 'opencode-go':
                effort_and_approval(f, sink)
            else:
                configure(f, sink, family, 'big-pickle', allowed=[])
                (normalized,) = ask(f, sink, 'Zen wire family normalizes Big Pickle under an ordinary key',
                                    'BiG PiCkLe', [POST], turns=[answer(REPLY)])
                assert normalized['model'] == 'big-pickle', normalized
    print('OK: named direct routes preserve key, model and tool policy; no retries, redirects or reroutes')


if __name__ == '__main__':
    main()
