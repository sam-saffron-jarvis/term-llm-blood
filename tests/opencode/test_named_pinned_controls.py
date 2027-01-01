#!/usr/bin/env python3
"""Named pinned OpenCode Go boundaries using a copied CLI and loopback only."""

from collections import deque
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from scoped_effort_parity import RESERVED
from opencode_fixture import resp
from test_scoped_shared import Handler, tool_events, wire
from test_grok_journey import egress_sink


FAMILY = 'opencode-go'
NAME = 'kiln-review'
NEIGHBOR = 'kiln-review-lab'
MODEL = 'gpt-6-luna'
SELECTOR = MODEL + '-high'
ALLOWED = (MODEL, SELECTOR)
MOUNT = '/fixture/kiln/scoped'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
MODELS = ('GET', MOUNT + '/models')
PUBLIC = ('GET', '/metadata/api.json')
POST = ('POST', MOUNT + '/responses')
RESOLUTION = (DISCOVERY, MODELS, PUBLIC)
BOUND = (*RESOLUTION, POST)
PROMPT = 'Inspect the synthetic permission boundary.'
REPLY = 'The synthetic scoped request completed.'
DIRECT_KEY = 'unused-synthetic-direct-key'
DIRECT_HEADER = 'unused-synthetic-direct-header'
DIAGNOSTIC = 'private-synthetic-peer-diagnostic'


def row(name, mount, route, allowed):
    return {'id': name, 'family': 'inference', 'config': {'type': FAMILY, 'allowed_models': allowed},
            'routes': [{'name': route, 'profile': FAMILY, 'local_prefix': mount + '/',
                        'websocket': False}]}


def stream(events):
    return 200, wire(events), 'text/event-stream'


class Controls(Fixture):
    def __init__(self, binary, sink):
        super().__init__()
        self.source, self.sink = binary, sink

    def _setup(self, root):
        super()._setup(root)
        standalone = root / 'standalone'
        standalone.mkdir(mode=0o700)
        self.binary = standalone / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(standalone), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/metadata')
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[name] = self.env[name.lower()] = self.sink
        self.bearer = 'Bearer ' + self.token
        self.config.chmod(0o600)

    def configure(self, selected, *, local=ALLOWED, remote=ALLOWED, role=None,
                  live=(MODEL,), advertised=True, faults=None, turns=(), efforts=('high',)):
        self.trace = []
        self.faults = dict(faults or {})
        self.turns = deque(turns)
        decoy_policy = (*ALLOWED, selected)
        owners = [row(FAMILY, '/fixture/canonical', 'canonical-route', decoy_policy),
                  row(NEIGHBOR, '/fixture/neighbor', 'neighbor-route' if advertised else NAME, decoy_policy)]
        if advertised:
            owners.append(row(NAME, MOUNT, 'actual-kiln-route', list(remote)))
        self.discovery = {'revision': 1, 'providers': owners}
        self.live = {'data': [{'id': item} for item in live]}
        # An Endpoint field can describe the family, but can't select a URL.
        # The catalog entry keyed by the alias is a decoy, not model metadata.
        models = {item: {
            'id': item,
            'provider': {'endpoint': self.provider_url + '/metadata-is-not-an-inference-root/responses'},
            'reasoning_options': [{'type': 'effort', 'values': efforts}],
        } for item in {MODEL, selected, *live}}
        self.public = {
            FAMILY: {'models': models},
            NAME: {'models': {MODEL: {'id': MODEL, 'provider': {'npm': '@ai-sdk/google'}}}},
        }
        profiles = ''.join(f'''  {name}:
    type: {FAMILY}
    model: {selected}
    allowed_models: {json.dumps(allowed)}
    base_url: "{self.provider_url}/direct/{name}"
    api_key: {DIRECT_KEY}
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
''' for name, allowed in ((NAME, local), (NEIGHBOR, decoy_policy), (FAMILY, decoy_policy)))
        self.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
{profiles}proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{NAME}, {NEIGHBOR}, {FAMILY}]
skills:
  enabled: false
''' + (f'''agents:
  preferences:
    developer:
      allowed_models: {json.dumps(role)}
''' if role is not None else ''), encoding='utf-8')

    def _handler(self):
        fx = self

        class Peer(Handler):
            def respond(self):
                op = self.command, self.path
                size = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(size) if 0 < size <= 1_048_576 else b''
                headers = self.record(fx.trace, body)
                blocked = {'proxy-authorization', 'x-api-key', 'x-goog-api-key', 'cookie', 'x-fixture-direct'}
                expected_auth = None if op == PUBLIC else [fx.bearer]
                if op == PUBLIC:
                    blocked |= {name for name in headers if name.startswith(('x-opencode-', 'x-term-llm-'))}
                safe = json.dumps({k: v for k, v in headers.items() if k != 'authorization'}).encode()
                secrets = (fx.token, DIRECT_KEY, DIRECT_HEADER, DIAGNOSTIC)
                if (headers.get('authorization') != expected_auth or blocked & headers.keys()
                        or any(secret.encode() in safe or secret.encode() in body for secret in secrets)
                        or (self.command == 'GET' and (body or 'transfer-encoding' in headers))):
                    fx._record_error('wrong method, credentials, attribution, or leak')
                    return self.deny()
                if op in fx.faults:
                    # A retry gets the normal response, so the fault cannot
                    # hide a retry, protocol switch, or recovered success.
                    return self.reply(fx.faults.pop(op), json.dumps({'error': {
                        'message': DIAGNOSTIC + ' ' + fx.token,
                    }}).encode())
                if op == DISCOVERY:
                    return self.doc(fx.discovery)
                if op == MODELS:
                    return self.doc(fx.live)
                if op == PUBLIC:
                    return self.doc(fx.public)
                if op == POST:
                    return self.reply(*(fx.turns.popleft() if fx.turns else stream(resp(REPLY))))
                return self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_OPTIONS = respond
            do_PUT = do_PATCH = do_DELETE = do_TRACE = respond

        return Peer

    def ask(self, label, expected, *, selected=SELECTOR, succeeds=False, detail=None,
            tools='none', wire_model=MODEL, effort='high', **settings):
        self.configure(selected, **settings)
        result = subprocess.run(
            # Go's --text includes tool status rows; this fixture checks the
            # response itself and asserts the tool outcome on the wire below.
            [self.binary, '--config', self.config, 'ask', '--porcelain', '--no-spinner', '--no-session',
             '--no-search', '--skills', 'none', '--approval', 'prompt', '--tools', tools,
             '-p', f'{NAME}:{selected}', *(['@developer'] if settings.get('role') is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6,
        )
        output = result.stdout + result.stderr
        assert not any(secret in output for secret in (self.token, DIRECT_KEY, DIRECT_HEADER, DIAGNOSTIC)), label
        actual = tuple((method, path) for method, path, _, _ in self.trace)
        assert actual == expected, (label, actual, expected, result)
        assert not self.faults and not self.turns, (label, 'scripted reply not consumed')
        assert list(self.binary.parent.iterdir()) == [self.binary], (label, 'standalone changed')
        if actual:
            assert 'provider sdk adapter' not in output.lower(), (label, result)
        if succeeds:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
        else:
            assert result.returncode != 0 and result.stderr.strip() and REPLY not in output, (label, result)
        if detail is not None:
            assert detail.lower() in output.lower(), (label, result)
        bodies = [json.loads(body) for method, _, _, body in self.trace if method == 'POST']
        for body in bodies:
            assert body['model'] == wire_model and body['stream'] is True and body['store'] is False, (label, body)
            assert {'messages', 'previous_response_id'}.isdisjoint(body), (label, body)
            assert body.get('reasoning', {}).get('effort') == effort, (label, body)
            assert PROMPT in json.dumps(body['input']), (label, body)
        self.assert_clean()
        return bodies


def admission(fx):
    fx.ask('exact named route and exact pinned suffix', BOUND, succeeds=True)
    fx.ask('sibling route name and canonical ID do not select the missing named provider',
           (DISCOVERY,), advertised=False)
    fx.ask('public metadata cannot grant an unavailable model', (DISCOVERY, MODELS), live=('sample-other',))
    fx.ask('local requested selector ceiling', (), local=(MODEL,), detail='allowed_models')
    fx.ask('discovery requested selector ceiling', (DISCOVERY,), remote=(MODEL,), detail='allowed_models')
    fx.ask('local resolved base ceiling', RESOLUTION, local=(SELECTOR,), detail='allowed_models')
    fx.ask('discovery resolved base ceiling', RESOLUTION, remote=(SELECTOR,), detail='allowed_models')
    fx.ask('canonical and sibling role allowance does not grant named identity', (),
           role=(f'{FAMILY}:*', f'{NEIGHBOR}:*'), detail='allowed_models')
    fx.ask('named role checks resolved base', RESOLUTION,
           role=(f'{NAME}:{SELECTOR}', f'{FAMILY}:*'), detail='allowed_models')
    fx.ask('named role allows the requested selector and its resolved base', BOUND, succeeds=True,
           role=(f'{NAME}:{SELECTOR}', f'{NAME}:{MODEL}'))
    fx.ask('scoped literal is not split even when both literal and base are advertised', BOUND, succeeds=True,
           live=(SELECTOR, MODEL), local=(SELECTOR,), remote=(SELECTOR,), wire_model=SELECTOR, effort=None)
    fx.ask('static effort support cannot substitute for scoped metadata', RESOLUTION, efforts=('low',))
    fx.ask('public efforts cannot reinterpret a fast model as its shorter neighbor', (DISCOVERY, MODELS),
           selected='deepseek-v4-pro-fast', local=('deepseek-v4-pro', 'deepseek-v4-pro-fast'),
           remote=('deepseek-v4-pro', 'deepseek-v4-pro-fast'), live=('deepseek-v4-pro',), efforts=('fast',))
    typos = [MODEL + '-hiigh', MODEL.upper(), 'gemini-4-argonn', 'deepseek-v4.1-flaash', 'claude-haiku-5-55']
    for typo in typos + [name + '99-synthetic-typo' for name in RESERVED]:
        # Even matching availability, public metadata, and permissive lists
        # can't cause a reserved-family typo to start native lookup.
        fx.ask('unrecognized reserved-family selector ' + typo, (), selected=typo,
               local=(MODEL, typo), remote=(MODEL, typo), live=(MODEL, typo))


def terminal_failures(fx):
    for i, (step, status) in enumerate(zip(BOUND, (403, 503, 503, 429)), start=1):
        fx.ask('single failed ' + str(step), BOUND[:i], faults={step: status}, detail=str(status))
    incomplete = stream(resp('Partial synthetic reply.')[:1])
    fx.ask('incomplete inference must not retry or change protocols', BOUND, turns=(incomplete,))
    fx.ask('independent identical request can complete', BOUND, succeeds=True)


def approvals(fx):
    target = fx.workspace / 'preserve.txt'
    target.write_text('Keep this fixture unchanged.\n', encoding='utf-8')
    before = (target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_ino)
    ident = 'call_named_pinned_write'
    write = stream(tool_events('write_file', {'path': target.name, 'content': 'Unapproved.\n'}, ident))
    (disabled,) = fx.ask('provider cannot grant tools', BOUND, turns=(write,), detail='tools are disabled')
    assert not disabled.get('tools')
    first, follow = fx.ask('prompt approval cannot become an implicit grant', (*BOUND, POST), succeeds=True,
                           tools='write_file', turns=(write, stream(resp(REPLY))))
    assert sorted(tool['name'] for tool in first['tools']) == ['manage_workspace', 'write_file'], first
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert receipt['call_id'] == ident and 'interactive approval required' in receipt['output'].lower(), receipt
    assert (target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_ino) == before


def main():
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    with egress_sink() as (sink, attempts), Controls(Path(sys.argv[1]).resolve(strict=True), sink) as fx:
        admission(fx)
        terminal_failures(fx)
        approvals(fx)
        assert not attempts, 'external fallback attempted'
    print('PASS: named pinned OpenCode Go selection, denial, terminal failures and approval (loopback only)')


if __name__ == '__main__':
    main()
