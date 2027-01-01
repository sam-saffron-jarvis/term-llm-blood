#!/usr/bin/env python3
"""Named Zen delegation boundaries using a copied CLI and disposable HTTP peers."""

from collections import defaultdict, deque
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from developer_context_fixture import authored_user, offers_plan
from web_agent_fixture import Fixture, last_user, receipt, tool_names
from opencode_fixture import answer, call
from test_scoped_shared import Handler
from test_grok_journey import egress_sink
from test_tagged_controls import document, stream


ALIAS = 'atelier-review'
SIBLING = 'atelier-review-lab'
FAMILY = 'zen'
MODEL = 'atelier-model-v1'
NEAR = 'atelier-model-v2'
TAG = 'Fixture.zen-1'
DIRECT_KEY = 'synthetic-inactive-zen-key'
DIRECT_HEADER = 'synthetic-inactive-zen-header'
PRIVATE = 'synthetic-private-zen-diagnostic'
PROMPT = 'Answer the synthetic named Zen boundary check.'
REPLY = 'The selected Zen fixture completed.'
DECOY = 'A different Zen mount replied.'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')


def row(name, mount, allowed, *, kind=FAMILY, route=None):
    return {'id': name, 'family': 'inference', 'config': {'type': kind, 'allowed_models': allowed},
            'routes': [{'name': route or name + '-http', 'profile': FAMILY,
                        'local_prefix': mount + '/', 'websocket': False}]}


class Controls(Fixture):
    def __init__(self, binary, sink):
        super().__init__()
        self.source, self.sink = binary, sink

    def _setup(self, root):
        super()._setup(root)
        private_bin = root / 'bin'
        private_bin.mkdir(mode=0o700)
        self.binary = private_bin / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(private_bin), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.sink + '/blocked-public-catalog')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.config.chmod(0o600)
        self.caller = 'sk-tlp-' + token_hex(32)
        self.mounts = {name: '/scoped/' + token_hex(8) for name in (ALIAS, SIBLING, FAMILY)}
        self.chat = ('POST', self.mounts[ALIAS] + '/chat/completions')
        self.models = ('GET', self.mounts[ALIAS] + '/models')
        self.direct = ('POST', '/direct/' + ALIAS + '/chat/completions')

    def _handler(self):
        fx = self

        class Peer(Handler):
            def respond(self):
                op = self.command, self.path
                size = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(size) if 0 < size <= 1_048_576 else b''
                heads = self.record(fx.trace, raw)
                private_heads = json.dumps({k: v for k, v in heads.items() if k != 'authorization'})
                expected = DIRECT_KEY if op == fx.direct and fx.allow_direct else fx.bearer
                if (heads.get('authorization') != ['Bearer ' + expected]
                        or (self.command == 'GET' and (raw or 'transfer-encoding' in heads))
                        or {'cookie', 'proxy-authorization', 'x-api-key', 'x-fixture-direct'} & heads.keys()
                        or any(secret in private_heads or secret.encode() in raw for secret in fx.secrets)):
                    fx._record_error('wrong credential or private value outside scoped authorization')
                    return self.deny()
                pending = fx.scripted.get(op)
                status, mime, body, headers = (pending.popleft() if pending else
                                               fx.normal.get(op, document({}, 404)))
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(body)))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(body)
                    except ConnectionError:
                        pass

            do_GET = do_POST = do_CONNECT = do_HEAD = do_OPTIONS = respond
            do_PUT = do_PATCH = do_DELETE = do_TRACE = respond

        return Peer

    def configure(self, *, startup=MODEL, tagged=False, local=(MODEL,), remote=(MODEL,), role=None,
                  discovery='exact', live=(MODEL,), scripts=(), scope=None, enabled=True):
        self.trace, self.normal, self.scripted = [], {}, defaultdict(deque)
        self.bearer = self.caller + ('.' + TAG if tagged else '')
        self.secrets = (self.caller, DIRECT_KEY, DIRECT_HEADER, PRIVATE)
        self.allow_direct = scope not in (None, '')
        providers, profiles = [], []
        for name, mount in self.mounts.items():
            selected = name == ALIAS
            decoy_allow = list(dict.fromkeys((startup, MODEL, NEAR, *local, *remote)))
            record = row(name, mount, remote if selected else decoy_allow)
            if selected and discovery == 'conflicting':
                record['config']['type'] = 'openai_compatible'
            if selected and discovery == 'ambiguous':
                record['routes'].extend(row(name, '/also-scoped', remote, route='second-http')['routes'])
            if name == SIBLING and discovery == 'missing':
                # A route name matching the selected ID is not a grant of it.
                record['routes'][0]['name'] = ALIAS
            if not (selected and discovery == 'missing'):
                providers.append(record)
            self.normal['GET', mount + '/models'] = document({'object': 'list', 'data': [
                {'id': model, 'object': 'model'} for model in (live if selected else (NEAR,))]})
            self.normal['POST', mount + '/chat/completions'] = stream(answer(REPLY if selected else DECOY))
            direct_headers = '' if self.allow_direct else f'    headers: {{X-Fixture-Direct: {DIRECT_HEADER}}}\n'
            profile_enabled = str(enabled if selected else True).lower()
            profiles.append(f'''  {name}:
    type: zen
    enabled: {profile_enabled}
    model: {json.dumps(startup if selected else NEAR)}
    allowed_models: {json.dumps(local if selected else decoy_allow)}
    base_url: "{self.provider_url}/direct/{name}"
    api_key: {DIRECT_KEY}
{direct_headers}''')
        self.normal[DISCOVERY] = document({'revision': 1, 'providers': providers})
        if self.allow_direct:
            self.normal[self.direct] = stream(answer(REPLY))
        for op, response in scripts:
            self.scripted[op].append(response)
        scope_line = f'providers: [{ALIAS}, {SIBLING}, {FAMILY}]' if scope is None else scope
        scope_line = f'  {scope_line}\n' if scope_line else ''
        tag_line = f'  tag: {TAG}\n' if tagged else ''
        role_config = '' if role is None else f'''agents:
  preferences:
    developer:
      allowed_models: {json.dumps(role)}
'''
        self.config.write_text(f'''default_provider: {ALIAS}
provider_discovery: config
providers:
{''.join(profiles)}proxy:
  url: "{self.provider_url}"
  token: "{self.caller}"
{scope_line}{tag_line}skills:
  enabled: false
{role_config}''', encoding='utf-8')

    def fault(self, status):
        headers = {307: (('Location', self.sink + '/must-not-follow'),),
                   429: (('Retry-After', '0'),)}.get(status, ())
        return document({'error': {'message': PRIVATE + ' ' + self.caller}}, status, headers)

    def invoke(self, label, args, expected, *, error=None, allow_preflight_refusal=False):
        result = subprocess.run(
            [self.binary, '--config', self.config, *args], cwd=self.workspace, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', timeout=4,
        )
        output = result.stdout + result.stderr
        assert all(secret not in output for secret in (*self.secrets, DECOY)), (label, 'private output')
        actual = tuple((method, path) for method, path, _, _ in self.trace)
        assert actual in expected, (label, actual, expected, result)
        assert all(not queue for queue in self.scripted.values()), (label, 'scripted reply not consumed')
        assert list(self.binary.parent.iterdir()) == [self.binary], label
        self.assert_clean()
        if allow_preflight_refusal and not actual and result.returncode != 0:
            # Non-delegated configurations may require the SDK. The invariant
            # is that standalone never borrows an active proxy grant for them.
            assert result.stderr.strip() and not result.stdout, (label, result)
            return None, []
        assert 'provider sdk adapter' not in output.lower(), (label, output)
        if error is None:
            assert result.returncode == 0, (label, result)
        else:
            assert result.returncode != 0 and result.stderr.strip() and REPLY not in output, (label, result)
            assert error.lower() in output.lower(), (label, result)
        posts = [json.loads(raw) for method, _, _, raw in self.trace if method == 'POST']
        return result.stdout, posts

    def ask(self, label, *, selector=MODEL, wire=MODEL, effort=None, tools='none', expected=None,
            error=None, allow_preflight_refusal=False, **settings):
        self.configure(startup=selector, **settings)
        stdout, bodies = self.invoke(label, ['ask', '--porcelain', '--no-spinner', '--no-search', '--no-session',
            '--skills', 'none', '--approval', 'prompt', '--tools', tools, '-p', f'{ALIAS}:{selector}',
            *(['@developer'] if settings.get('role') is not None else []), PROMPT],
            ((DISCOVERY, self.chat),) if expected is None else expected, error=error,
            allow_preflight_refusal=allow_preflight_refusal)
        if error is None and stdout is not None:
            assert stdout.strip() == REPLY, (label, stdout)
        for body in bodies:
            assert body['model'] == wire and body['stream'] is True, (label, body)
            # @developer conversations also carry the folded developer context.
            user = last_user(body)
            if settings.get('role') is not None:
                user = authored_user(user, plan=offers_plan(body))
            assert user == PROMPT and 'input' not in body, (label, body)
            assert body.get('reasoning_effort') == effort, (label, body)
        return bodies

    def listing(self, label, *, expected=None, error=None, **settings):
        self.configure(**settings)
        stdout, _ = self.invoke(label, ['models', '-p', ALIAS, '--json'],
                               ((DISCOVERY, self.models),) if expected is None else expected, error=error)
        if error is None:
            assert [entry['id'] for entry in json.loads(stdout)] == [MODEL], (label, stdout)
        else:
            assert not stdout, (label, stdout)


def scope(fx):
    fx.ask('scoped untagged grant')
    fx.ask('scoped tagged grant', tagged=True)
    fx.ask('proxy-all still chooses the exact alias', tagged=True, scope='')
    # An empty grant list has an existing working direct path. The other
    # exclusions must never use the scoped Zen mount, even if the direct
    # config becomes supported without the SDK in a future version.
    fx.ask('empty grant list selects direct configuration', scope='providers: []', tagged=True,
           expected=((fx.direct,),))
    for rule in ('providers: [zen]', f'direct: [{ALIAS}]', 'direct: [zen]'):
        fx.ask(rule, scope=rule, tagged=True, expected=((), (fx.direct,)), allow_preflight_refusal=True)
    fx.ask('disabled alias cannot borrow an enabled profile', enabled=False, expected=((),), error='disabled')
    for binding in ('missing', 'ambiguous', 'conflicting'):
        fx.ask(binding + ' exact binding cannot infer at a decoy', tagged=True, discovery=binding,
               expected=((DISCOVERY,),), error='')
    fx.listing('absent exact alias cannot borrow a live catalog', discovery='missing',
               expected=((DISCOVERY,),), error='')


def authority(fx):
    fx.ask('a remote grant cannot bypass the local allowlist', local=(NEAR,),
           expected=((), (DISCOVERY,)), error='allowed_models')
    fx.ask('a local grant cannot bypass the remote allowlist', remote=(NEAR,),
           expected=((DISCOVERY,),), error='allowed_models')
    fx.ask('canonical and sibling agent grants do not grant the alias', role=('zen:*', f'{SIBLING}:*'),
           expected=((), (DISCOVERY,)), error='allowed_models')

    for selector, wire, effort in (('big_pickle', 'big-pickle', None), (MODEL + '-high', MODEL, 'high')):
        both = (selector, wire)
        settings = dict(tagged=True, selector=selector, wire=wire, effort=effort)
        for restricted in (selector, wire):
            fx.ask('both original and resolved IDs must be allowed locally', local=(restricted,), remote=both,
                   expected=((), (DISCOVERY,)), error='allowed_models', **settings)
            fx.ask('both original and resolved IDs must be allowed remotely', local=both, remote=(restricted,),
                   expected=((DISCOVERY,),), error='allowed_models', **settings)
        fx.ask('resolved ID also needs an exact-alias role grant', local=both, remote=both,
               role=(f'{ALIAS}:{selector}', f'{FAMILY}:{wire}'), expected=((), (DISCOVERY,)),
               error='allowed_models', **settings)
        fx.ask('both IDs are allowed on the selected alias', local=both, remote=both,
               role=tuple(f'{ALIAS}:{model}' for model in both), **settings)
    fx.configure(local=(), remote=())
    yaml = fx.config.read_text(encoding='utf-8')
    fx.config.write_text(yaml.replace(f'    model: "{MODEL}"\n', ''), encoding='utf-8')
    stdout, _ = fx.invoke('live listing without a startup model', ['models', '-p', ALIAS],
                          ((DISCOVERY, fx.models),))
    assert f'Available models from {ALIAS}:' in stdout and f'  {MODEL}\n' in stdout
    assert f'    {ALIAS}:' in stdout and NEAR not in stdout
    fx.listing('Zen filtering and allowlists are scoped to the selected model catalog', tagged=True,
               local=(MODEL, NEAR, 'approved-but-not-live', 'big-pickle', 'trial-FrEe'),
               remote=(MODEL, 'remote-only', 'approved-but-not-live', 'big-pickle', 'trial-FrEe'),
               live=(NEAR, 'remote-only', 'big-pickle', 'trial-FrEe', MODEL))


def failures(fx):
    for op, status, expected in ((DISCOVERY, 403, (DISCOVERY,)),
                                 (fx.chat, 429, (DISCOVERY, fx.chat)),
                                 (fx.chat, 307, (DISCOVERY, fx.chat))):
        # A second request would succeed. It must never hide this failure.
        fx.ask(f'HTTP {status} is terminal at {op[0]}', tagged=True,
               scripts=((op, fx.fault(status)),), expected=(expected,), error='')
    delta, _ = answer('A partial fixture response.')
    fx.ask('an interrupted stream cannot replay', scripts=((fx.chat, stream([delta], complete=False)),), error='')
    proposal, _ = call('read_file', {'path': fx.read_path.name}, 'incomplete')
    with watch_effect(fx.read_path, opens=True) as opened:
        fx.ask('a partial batch must not execute an otherwise allowed tool', tools='read_file',
               scripts=((fx.chat, stream([proposal], complete=False)),), error='')
        assert not opened()
    fx.listing('HTTP catalog failure is terminal', scripts=((fx.models, fx.fault(503)),), error='')
    fx.listing('a live Zen catalog cannot be an SDK-decoded ID array',
               scripts=((fx.models, document([MODEL])),), error='invalid delegated model catalog')
    fx.ask('independent healthy turn works after faults', tagged=True)


def approval(fx):
    target = fx.workspace / 'preserve.txt'
    target.write_bytes(b'Keep this disposable file unchanged.\n')

    def state():
        stat = target.stat()
        return target.read_bytes(), stat.st_ino, stat.st_mtime_ns, stat.st_mode

    before = state()
    ident = 'call_' + token_hex(8)
    args = {'path': target.name, 'content': 'This write was not approved.\n'}
    proposal = stream(call('write_file', args, ident))
    (initial,) = fx.ask('provider cannot grant disabled tools', scripts=((fx.chat, proposal),), error='tools are disabled')
    assert not tool_names(initial) and state() == before
    selector = MODEL + '-high'
    settings = dict(tagged=True, selector=selector, effort='high', local=(selector, MODEL),
                    remote=(selector, MODEL), tools='write_file', expected=((DISCOVERY, fx.chat, fx.chat),))
    initial, follow = fx.ask('enabled writes still need explicit approval', scripts=((fx.chat, proposal),), **settings)
    assert tool_names(initial) == {'manage_workspace', 'write_file'}
    denied = receipt(follow['messages'], ident, 'write_file', args)
    assert 'interactive approval required' in denied.lower() and state() == before, denied
    fx.ask('a throttled continuation cannot rediscover, retry or switch protocol',
           scripts=((fx.chat, proposal), (fx.chat, fx.fault(429))), error='', **settings)
    assert state() == before


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit('supply an absolute path to an executable')
    with egress_sink() as (sink, attempts), Controls(binary.resolve(strict=True), sink) as fx:
        scope(fx)
        authority(fx)
        failures(fx)
        approval(fx)
        assert not attempts, 'unexpected outbound HTTP, catalog lookup or redirect'
    print('PASS: named Zen route isolation, model authority, terminal failures and approvals (loopback only)')


if __name__ == '__main__':
    main()
