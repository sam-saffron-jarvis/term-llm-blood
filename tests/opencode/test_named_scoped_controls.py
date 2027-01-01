#!/usr/bin/env python3
"""Standalone named delegated OpenCode Go failure/permission controls.

All network traffic is to non-forwarding numeric loopback fixtures. The
public metadata document describes the model but cannot authorize a route.
"""

from collections import deque
import json
import os
from pathlib import Path
from shutil import copy2
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp
from test_scoped_shared import Handler


NAME = 'quarry-desk'
NEARBY = 'quarry-desk-lab'
FAMILY = 'opencode-go'
MODEL = 'boundary-fixture-47'
SELECTOR = MODEL + '-high'
MOUNT = '/fixture/private/nested-quarry'
SIBLING_MOUNT = '/fixture/private/sibling'
CANONICAL_MOUNT = '/fixture/private/canonical'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
MODELS = ('GET', MOUNT + '/models')
PUBLIC = ('GET', '/metadata/api.json')
POST = ('POST', MOUNT + '/responses')
METADATA = (DISCOVERY, MODELS, PUBLIC)
BOUND = (*METADATA, POST)
PROMPT = 'Check the synthetic scoped authorization.'
REPLY = 'The synthetic scoped authorization succeeded.'
PRIVATE = 'synthetic-peer-diagnostic'
DIRECT = ('synthetic-selected-direct', 'synthetic-nearby-direct', 'synthetic-canonical-direct')


def row(key, mount, route, *, family='inference', profile=FAMILY, kind=FAMILY,
        allowed=(SELECTOR, MODEL)):
    return {'id': key, 'family': family, 'routes': [
        {'name': route, 'profile': profile, 'local_prefix': mount + '/', 'websocket': False},
    ], 'config': {'type': kind, 'allowed_models': list(allowed)}}


def sse(events):
    return b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events)


def stream(events):
    return 200, sse(events) + b'data: [DONE]\n\n', 'text/event-stream'


class Controls(Fixture):
    def __init__(self, source):
        super().__init__()
        self.source = source

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        copy2(self.source, self.binary)
        assert list(standalone.iterdir()) == [self.binary] and not self.binary.samefile(self.source)
        self.proxy_key = self.token + '-scoped'
        self.secrets = (self.proxy_key, *DIRECT, PRIVATE, 'synthetic-local-header')
        self.env.update(PATH=str(standalone), NO_COLOR='1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/metadata',
                        NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(Handler):
            def handle_request(self):
                op = self.command, self.path
                n = int(self.headers.get('Content-Length', '0'))
                payload = self.rfile.read(n) if 0 < n <= 1_048_576 else b''
                headers = self.record(fx.trace, payload)
                if op == PUBLIC:
                    return self.doc({FAMILY: {'models': {MODEL: {
                        'id': MODEL, 'provider': {'npm': '@ai-sdk/openai'},
                        'reasoning_options': [{'type': 'effort', 'values': ['high']}],
                    }}}})
                if headers.get('authorization') != ['Bearer ' + fx.proxy_key]:
                    return self.deny()
                if op == DISCOVERY:
                    return self.reply(fx.discovery_status, json.dumps(fx.discovery).encode())
                if op == MODELS and fx.models_status != 200:
                    return self.reply(fx.models_status, fx.peer_error)
                if self.command == 'GET' and self.path in (
                    MODELS[1], SIBLING_MOUNT + '/models', CANONICAL_MOUNT + '/models',
                ):
                    return self.doc({'data': [{'id': MODEL}]})
                if self.command == 'POST' and self.path in (
                    POST[1], SIBLING_MOUNT + '/responses', CANONICAL_MOUNT + '/responses',
                ):
                    response = fx.turns.popleft() if fx.turns else stream(resp(REPLY))
                    return self.reply(*response)
                # Includes alternate protocol requests and any external proxy
                # traffic; the fixture never forwards anything.
                return self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_OPTIONS = handle_request
            do_PUT = do_PATCH = do_DELETE = do_TRACE = handle_request

        return Peer

    def configure(self, *, local=(SELECTOR, MODEL), remote=(SELECTOR, MODEL), role=None,
                  enabled=True, present=True, family='inference', profile=FAMILY,
                  kind=FAMILY, discovery_status=200, models_status=200, turns=(),
                  sibling_route='sibling-decoy', advertised=NAME, default=SELECTOR):
        default_line = f'    model: {default}\n' if default else ''
        self.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
  {NAME}:
    type: {FAMILY}
    enabled: {str(enabled).lower()}
{default_line}    allowed_models: {json.dumps(local)}
    base_url: "{self.provider_url}/must-not-use-selected-direct"
    api_key: {DIRECT[0]}
    headers:
      X-Fixture-Local: synthetic-local-header
  {NEARBY}:
    type: {FAMILY}
    model: {SELECTOR}
    allowed_models: {json.dumps([SELECTOR, MODEL])}
    base_url: "{self.provider_url}/must-not-use-nearby-direct"
    api_key: {DIRECT[1]}
  {FAMILY}:
    type: {FAMILY}
    model: {SELECTOR}
    allowed_models: {json.dumps([SELECTOR, MODEL])}
    base_url: "{self.provider_url}/must-not-use-canonical-direct"
    api_key: {DIRECT[2]}
proxy:
  url: "{self.provider_url}"
  token: "{self.proxy_key}"
  providers: [{NAME}]
skills:
  enabled: false
''' + (f'''agents:
  preferences:
    developer:
      allowed_models: {json.dumps(role)}
''' if role is not None else ''), encoding='utf-8')
        self.trace = []
        self.turns = deque(turns)
        self.peer_error = json.dumps({'error': {'message': f'{PRIVATE} {self.proxy_key}'}}).encode()
        # A valid canonical grant and a valid nearby grant are not selected.
        # When the exact ID is absent, also check a *route name* that happens
        # to equal the configured YAML key (Go disallows that collision when
        # the exact discovery provider ID is actually present).
        candidates = [row(FAMILY, CANONICAL_MOUNT, 'canonical-decoy'),
                      row(NEARBY, SIBLING_MOUNT, sibling_route if present else NAME)]
        if present:
            candidates.append(row(advertised, MOUNT, 'advertised-quarry-mount', family=family,
                                  profile=profile, kind=kind, allowed=remote))
        self.discovery_status, self.models_status = discovery_status, models_status
        self.discovery = {'revision': 1, 'providers': candidates} if discovery_status == 200 else {
            'error': {'message': f'{PRIVATE} {self.proxy_key}'},
        }

    def ask(self, label, expected, *, error=None, tools='none', pin=f'{NAME}:{SELECTOR}', **settings):
        self.configure(**settings)
        result = subprocess.run(
            [self.binary, 'ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
             '--tools', tools, '--skills', 'none', '--approval', 'prompt', '-p', pin,
             *(['@developer'] if settings.get('role') is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=5,
        )
        rendered = result.stdout + result.stderr
        assert not any(secret in rendered for secret in self.secrets), (label, 'private diagnostic escaped')
        seen = tuple((method, path) for method, path, _, _ in self.trace)
        assert seen == expected, (label, seen, expected)
        if seen:
            assert 'provider sdk adapter' not in rendered.lower(), (label, 'SDK fallback after native I/O')
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
        else:
            assert result.returncode != 0 and REPLY not in rendered and result.stderr.strip(), (label, result)
            assert error.lower() in rendered.lower(), (label, result)

        posts = []
        for method, path, headers, raw in self.trace:
            public = (method, path) == PUBLIC
            if public:
                assert not any(name.startswith(('x-opencode-', 'x-term-llm-')) for name in headers), label
                assert 'authorization' not in headers and 'term-llm' not in str(headers.get('user-agent', '')).lower(), label
            else:
                assert headers.get('authorization') == ['Bearer ' + self.proxy_key], (label, path)
            assert not {'proxy-authorization', 'x-api-key', 'x-goog-api-key', 'cookie', 'x-fixture-local'} & headers.keys()
            safe_headers = {k: v for k, v in headers.items() if k != 'authorization'}
            assert all(secret not in json.dumps(safe_headers) and secret.encode() not in raw
                       for secret in self.secrets), (label, path, 'private value outside scoped authorization')
            if method == 'GET':
                assert not raw, (label, path)
                continue
            body = json.loads(raw)
            assert body['model'] == MODEL and body['stream'] is True, (label, body)
            assert body['reasoning']['effort'] == 'high' and body['store'] is False, (label, body)
            assert 'input' in body and 'messages' not in body and 'previous_response_id' not in body, (label, body)
            assert PROMPT in json.dumps(body['input']), label
            posts.append(body)
        assert not self.turns, (label, 'scheduled inference response not consumed')
        return posts


def identity_and_admission(fx):
    fx.ask('exact advertised ID and expected family/profile', BOUND)
    fx.ask('canonical and route-name lookalikes do not grant the selected key', (DISCOVERY,),
           present=False, error='')
    fx.ask('case-only discovery ID difference is not a grant', (DISCOVERY,),
           advertised=NAME.upper(), error='')
    fx.ask('route name colliding with a different provider ID is ambiguous', (DISCOVERY,),
           sibling_route=NAME, error='')
    fx.ask('duplicate discovery ID cannot provide another grant', (DISCOVERY,),
           advertised=NEARBY, error='')
    fx.ask('the exact ID is not enough without the expected family', (DISCOVERY,),
           family='classification', error='')
    fx.ask('the exact ID is not enough without the expected route profile', (DISCOVERY,),
           profile='zen', error='')
    fx.ask('the exact ID does not override a conflicting discovered type', (DISCOVERY,),
           kind='zen', error='')
    fx.ask('the same proxy binding is eligible with the expected type', BOUND)

    fx.ask('no inherited default from canonical or sibling', (), default='', pin=NAME,
           error='OpenCode Go model is required')
    fx.ask('an explicit selector works without a configured default', BOUND, default='')
    fx.ask('disabled alias is rejected before any HTTP', (), enabled=False, error='disabled')
    fx.ask('selected local model authorization cannot be borrowed from another key', (),
           local=(MODEL,), error='allowed_models')
    fx.ask('resolved wire model requires a separate local allowance', METADATA,
           local=(SELECTOR,), error='allowed_models')
    fx.ask('selected discovery grant cannot be borrowed from another ID', (DISCOVERY,),
           remote=(MODEL,), error='allowed_models')
    fx.ask('resolved wire model requires a separate discovery allowance', METADATA,
           remote=(SELECTOR,), error='allowed_models')
    fx.ask('family and nearby wildcards do not allow the exact selected role identity', (),
           role=[f'{FAMILY}:*', f'{NEARBY}:*'], error='allowed_models')
    fx.ask('built-in role also checks the resolved wire model under the exact identity', METADATA,
           role=[f'{NAME}:{SELECTOR}', f'{FAMILY}:*'], error='allowed_models')
    fx.ask('both selected and wire models explicitly granted under the exact role identity', BOUND,
           role=[f'{NAME}:{SELECTOR}', f'{NAME}:{MODEL}'])


def terminal_failures(fx):
    fx.ask('discovery refusal does not retry or reroute', (DISCOVERY,), discovery_status=403, error='')
    fx.ask('scoped availability failure does not retry or reroute', (DISCOVERY, MODELS),
           models_status=503, error='503')
    error_body = json.dumps({'error': {'message': f'{PRIVATE} {fx.proxy_key}'}}).encode()
    fx.ask('one throttled inference POST, no retry or route switch', BOUND,
           turns=[(429, error_body)], error='429')
    fx.ask('one incomplete inference POST, no retry or route switch', BOUND,
           turns=[(200, sse(resp('Partial synthetic response.')[0:1]), 'text/event-stream')], error='')
    fx.ask('an independent invocation on the identical route with a complete stream works', BOUND)


def approvals(fx):
    target = fx.workspace / 'approval-control.txt'
    target.write_text('Unchanged fixture contents.\n', encoding='utf-8')

    def state():
        stat = target.stat()
        return target.read_bytes(), stat.st_ino, stat.st_mtime_ns, stat.st_mode

    before = state()
    ident = 'call_fixture_approval'
    write = stream(rcall('write_file', {'path': target.name, 'content': 'Unapproved fixture write.\n'}, ident))
    first, = fx.ask('unsolicited tool call cannot grant a write', BOUND,
                    turns=[write], error='tools are disabled')
    assert not first.get('tools') and state() == before
    first, follow = fx.ask('a write proposal without interactive approval is denied', (*BOUND, POST),
                           tools='write_file', turns=[write, stream(resp(REPLY))])
    assert sorted(tool['name'] for tool in first['tools']) == ['manage_workspace', 'write_file']
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert receipt['call_id'] == ident and 'interactive approval required' in receipt['output'].lower()
    assert state() == before


def main():
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        raise SystemExit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    with Controls(Path(sys.argv[1]).resolve()) as fx:
        identity_and_admission(fx)
        terminal_failures(fx)
        approvals(fx)
    print('PASS: named delegated OpenCode Go identity, scoped model ceilings, terminal failures and approval')


if __name__ == '__main__':
    main()
