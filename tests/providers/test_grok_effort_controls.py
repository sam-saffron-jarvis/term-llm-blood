#!/usr/bin/env python3
"""Scoped Grok effort ceilings, exact-model precedence, terminal I/O and approval."""

from collections import deque
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp


BASE = 'grok-4.6'
SELECTOR = BASE + '-high'
BOTH = (BASE, SELECTOR)
CUSTOM = 'grok-fixture-77'
CUSTOM_SELECTOR = CUSTOM + '-high'
DISCOVERY = '/_proxy/client/v2/providers'
PROMPT = 'Reply to the scoped Grok policy fixture.'
ANSWER = 'Scoped Grok policy fixture received.'
PRIVATE = 'synthetic-private-provider-detail'
BASE_CAP = 1699
LITERAL_CAP = 2345
REQUESTED_CAP = 4000


def catalog_row(model, cap, efforts=()):
    return {'id': model, 'api_backend': 'responses', 'max_completion_tokens': cap,
            'reasoning_efforts': [{'value': effort} for effort in efforts]}


def document(value, *, status=200, headers=()):
    return status, 'application/json', json.dumps(value).encode(), headers


def stream(events, *, finished=True):
    payload = b''.join(f'data: {json.dumps(event)}\n\n'.encode() for event in events)
    return 200, 'text/event-stream', payload + (b'data: [DONE]\n\n' if finished else b''), ()


SUCCESS = stream(resp(ANSWER))


class Controls(Fixture):
    def isolate(self, binary):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(binary, self.cli)
        assert list(bindir.iterdir()) == [self.cli] and not self.cli.samefile(binary)
        self.env.update(PATH=str(bindir), NO_COLOR='1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/blocked-public-catalog')
        self.config.chmod(0o600)

    def _handler(self):
        fixture = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def answer(self):
                op = self.command, self.path
                length = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(length) if 0 < length <= 1024 * 1024 else b''
                trusted = (self.headers.get_all('Authorization') == ['Bearer ' + fixture.token]
                           and not any(key in self.headers for key in (
                               'Proxy-Authorization', 'X-Fixture-Direct', 'X-Api-Key', 'Cookie', 'X-Userid')))
                fixture.trace.append((op, trusted, raw, self.headers.get('X-Grok-Model-Override')))
                reply = document({}, status=404)
                if not trusted:
                    reply = document({}, status=401)
                elif op == ('GET', DISCOVERY):
                    reply = fixture.discovery
                elif op == ('GET', fixture.mount + 'models'):
                    reply = fixture.catalog
                elif op == ('POST', fixture.mount + 'responses'):
                    # A retry gets a successful reply so it cannot be hidden by another failure.
                    reply = fixture.replies.popleft() if fixture.replies else SUCCESS
                status, mime, payload, headers = reply
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(payload)))
                for key, value in headers:
                    self.send_header(key, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(payload)
                    except ConnectionError:
                        pass

            # No forwarding: any unexpected egress attempt is a failing trace entry.
            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = answer

        return Peer

    def ask(self, label, expected, *, selector=SELECTOR, local=BOTH, remote=BOTH, role=None,
            rows=None, catalog=None, replies=(), error=None, tools='none',
            model=BASE, effort='high', cap=BASE_CAP):
        # A fresh mount per case, so independent cases never alias a catalog cache.
        self.mount = f'/fixture/grok-effort/{secrets.token_hex(6)}/'
        self.trace = []
        self.discovery = document({'revision': 1, 'providers': [{
            'id': 'grok', 'family': 'inference',
            'routes': [{'name': 'fixture-grok', 'profile': 'grok', 'local_prefix': self.mount,
                        'websocket': False}], 'config': {'allowed_models': remote},
        }]})
        self.catalog = catalog or document({'data': rows if rows is not None else [
            catalog_row(BASE, BASE_CAP),
        ]})
        self.replies = deque(replies)
        config = f'''default_provider: grok
provider_discovery: config
providers:
  grok:
    model: {BASE}
    allowed_models: {json.dumps(local)}
    base_url: {self.provider_url}/blocked-direct
    api_key: synthetic-unused-direct-token
    headers:
      X-Fixture-Direct: unused
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [grok]
'''
        if role is not None:
            config += ('agents:\n  preferences:\n    developer:\n'
                       f'      allowed_models: {json.dumps(["grok:" + item for item in role])}\n')
        self.config.write_text(config, encoding='utf-8')
        result = subprocess.run(
            [self.cli, 'ask', '--porcelain', '--no-session',
             '--no-search', '--skills', 'none', '--approval', 'prompt', '--tools', tools,
             '--max-output-tokens', str(REQUESTED_CAP), '-p', 'grok:' + selector,
             *(['@developer'] if role is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=4,
        )
        output = result.stdout + result.stderr
        assert PRIVATE not in output and self.token not in output, (label, 'private diagnostic escaped')
        assert 'provider sdk adapter' not in output.lower(), (label, 'unexpected SDK fallback')
        ops = {'discovery': ('GET', DISCOVERY), 'models': ('GET', self.mount + 'models'),
               'responses': ('POST', self.mount + 'responses')}
        trace = [op for op, *_ in self.trace]
        assert trace == [ops[item] for item in expected.split()], (label, trace, output)
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == ANSWER, (label, result)
        else:
            assert result.returncode != 0 and ANSWER not in output and result.stderr.strip(), (label, result)
            assert error.lower() in output.lower(), (label, result)
        assert not self.replies, (label, 'scheduled inference result was not consumed')
        posts = []
        for (method, path), trusted, raw, override in self.trace:
            assert trusted and self.token.encode() not in raw, (label, path, 'scoped auth mismatch')
            if method == 'GET':
                assert not raw, (label, path, 'unexpected GET body')
                continue
            body = json.loads(raw)
            assert body['model'] == override == model, (label, body, override)
            assert body['stream'] is True and body['store'] is False, (label, body)
            assert body['max_output_tokens'] == cap and 'messages' not in body, (label, body)
            assert PROMPT in json.dumps(body['input']), (label, body)
            if effort is None:
                assert 'reasoning' not in body, (label, body)
            else:
                assert body['reasoning'] == {'effort': effort, 'summary': 'auto'}, (label, body)
            posts.append(body)
        return posts


def model_controls(fx):
    for layer, rejected_at in [('local', ''), ('role', ''), ('remote', 'discovery')]:
        fx.ask(f'{layer} layer must admit the requested selector', rejected_at,
               **{layer: (BASE,)}, error='allowed_models')
    for layer in ('local', 'role', 'remote'):
        fx.ask(f'{layer} layer must separately admit the resolved base', 'discovery models',
               **{layer: (SELECTOR,)}, error='allowed_models')
    fx.ask('granting both IDs at all layers permits the split', 'discovery models responses', role=BOTH)
    fx.ask('the static CLI selector takes precedence even over a competing literal', 'discovery models responses',
           role=BOTH, rows=[catalog_row(BASE, BASE_CAP, ('low',)), catalog_row(SELECTOR, LITERAL_CAP)])
    custom_only = {'selector': CUSTOM_SELECTOR, 'local': (CUSTOM_SELECTOR,), 'remote': (CUSTOM_SELECTOR,),
                   'role': (CUSTOM_SELECTOR,), 'model': CUSTOM_SELECTOR, 'effort': None}
    fx.ask('a nonstatic exact literal needs no grant for the unused base', 'discovery models responses',
           **custom_only, cap=LITERAL_CAP,
           rows=[catalog_row(CUSTOM, BASE_CAP, ('high',)), catalog_row(CUSTOM_SELECTOR, LITERAL_CAP)])
    fx.ask('a nonstatic base without high leaves the literal unchanged', 'discovery models responses',
           **custom_only, cap=REQUESTED_CAP, rows=[catalog_row(CUSTOM, BASE_CAP, ('low',))])
    fx.ask('plain Grok keeps the original discovery and Responses path', 'discovery responses',
           selector=BASE, local=(BASE,), remote=(BASE,), role=(BASE,), effort=None, cap=REQUESTED_CAP)


def terminal_controls(fx):
    err = {'error': {'message': PRIVATE + ' ' + fx.token}}
    redirect = (('Location', fx.provider_url + '/alternate/responses'),)
    for status, headers in [(401, ()), (429, (('Retry-After', '0'),)), (307, redirect)]:
        fx.ask(f'catalog HTTP {status} cannot retry or redirect into inference', 'discovery models',
               catalog=document(err, status=status, headers=headers), error='')
        fx.ask(f'Responses HTTP {status} cannot retry or switch route', 'discovery models responses',
               replies=[document(err, status=status, headers=headers)], error='')
    for label, bad in [('empty', {'data': []}), ('not Responses', {'data': [{'id': BASE, 'api_backend': 'chat'}]}),
                       ('negative cap', {'data': [catalog_row(BASE, -1)]}),
                       ('too many rows', {'data': [catalog_row(BASE, BASE_CAP)] * 129}),
                       ('oversized', {'data': [catalog_row(BASE, BASE_CAP)], 'padding': 'x' * 1048576})]:
        fx.ask(label + ' catalog cannot trigger static inference', 'discovery models',
               catalog=document(bad), error='')
    fx.ask('a dropped Responses stream does not replay', 'discovery models responses',
           replies=[stream(resp('Unfinished fixture response.')[:1], finished=False)], error='')
    fx.ask('independent complete stream with the same scoped settings works', 'discovery models responses')


def approval_control(fx):
    target = fx.workspace / 'groks-approval.txt'
    target.write_bytes(b'Keep the disposable file unchanged.\n')

    def state():
        info = target.stat()
        return target.read_bytes(), info.st_ino, info.st_mtime_ns, info.st_mode

    start = state()
    ident = 'call_approval'
    proposal = stream(rcall('write_file', {'path': target.name, 'content': 'Unapproved change.\n'}, ident))
    first, = fx.ask('unsolicited write cannot be dispatched when tools are disabled', 'discovery models responses',
                    replies=[proposal], error='tools are disabled')
    assert not first.get('tools') and state() == start
    first, follow = fx.ask('a configured write tool is still gated by prompt approval',
                          'discovery models responses responses', tools='write_file', replies=[proposal, SUCCESS])
    assert sorted(tool['name'] for tool in first['tools']) == ['manage_workspace', 'write_file']
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert receipt['call_id'] == ident and 'interactive approval required' in receipt['output'].lower(), receipt
    assert state() == start


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    with Controls() as fixture:
        fixture.isolate(Path(sys.argv[1]).resolve(strict=True))
        model_controls(fixture)
        terminal_controls(fixture)
        approval_control(fixture)
    print('PASS: scoped Grok selector/base ceilings, exact literal, no retry or redirect, explicit approval')
