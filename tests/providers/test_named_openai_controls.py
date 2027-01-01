#!/usr/bin/env python3
"""Offline fail-closed controls for exact named OpenAI Responses proxy bindings."""

from collections import deque
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp
from test_grok_journey import egress_sink
from test_tagged_controls import document, stream


ALIAS = 'paper-review'
CANONICAL = 'openai'
SIBLING = 'paper-review-lab'
MODEL = 'paper-model-v1'
LOCAL_ONLY = 'local-only-fixture'
REMOTE_ONLY = 'remote-only-fixture'
TAG = 'fixture.lane-1'
DIRECT_KEY = 'synthetic-unused-openai-key'
DIRECT_HEADER = 'synthetic-unused-openai-header'
PRIVATE = 'synthetic-private-peer-message'
PROMPT = 'Answer the synthetic Responses boundary check.'
ANSWER = 'The selected Responses fixture completed.'
DECOY = 'The wrong fixture was reached.'
SUCCESS = stream(resp(ANSWER))
DISCOVERY = ('GET', '/_proxy/client/v2/providers')


def row(name, mount, *, profile=CANONICAL, allowed=(MODEL,), route_name=None):
    return {'id': name, 'family': 'inference', 'config': {'type': CANONICAL, 'allowed_models': allowed},
            'routes': [{'name': route_name or name + '-runtime', 'profile': profile,
                        'local_prefix': mount, 'websocket': True}]}


class Controls(Fixture):
    def isolate(self, binary, sink):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(binary, self.cli)
        assert list(bindir.iterdir()) == [self.cli] and not self.cli.is_symlink()
        assert not self.cli.samefile(binary)
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=sink + '/public-catalog')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = sink
        self.token = 'sk-tlp-' + token_hex(32)
        self.mounts = {name: '/scoped/' + token_hex(8) + '/' for name in (CANONICAL, SIBLING, ALIAS)}
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def respond(self):
                op = self.command, self.path
                length = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(length) if 0 < length <= 1024 * 1024 else b''
                other_headers = [value for name, value in self.headers.items() if name.lower() != 'authorization']
                trusted = (self.headers.get_all('Authorization') == [fx.bearer]
                           and not any(name in self.headers for name in (
                               'Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Fixture-Direct'))
                           and not any(secret.encode() in raw or any(secret in value for value in other_headers)
                                       for secret in (fx.token, DIRECT_KEY, DIRECT_HEADER)))
                fx.trace.append((op, trusted, raw))
                scheduled = fx.replies.get(op)
                if not trusted:
                    reply = document({}, 401)
                elif scheduled:
                    reply = scheduled.popleft()
                else:
                    reply = fx.endpoints.get(op, document({}, 404))
                status, mime, payload, headers = reply
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(payload)))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(payload)
                    except ConnectionError:
                        pass

            do_GET = do_POST = do_CONNECT = do_HEAD = do_OPTIONS = respond
            do_PUT = do_PATCH = do_DELETE = do_TRACE = respond

        return Peer

    def configure(self, *, tagged=False, local=(MODEL, LOCAL_ONLY), remote=(MODEL, REMOTE_ONLY),
                  role=None, routes='exact', fault=None, rounds=(), model=MODEL):
        self.trace, self.endpoints = [], {}
        self.bearer = 'Bearer ' + self.token + ('.' + TAG if tagged else '')
        mounts = self.mounts
        self.models_op = ('GET', mounts[ALIAS] + 'models')
        self.response_op = ('POST', mounts[ALIAS] + 'responses')
        providers, blocks = [], []
        for name, mount in mounts.items():
            selected = name == ALIAS
            models = list(dict.fromkeys((model, *local, *remote, LOCAL_ONLY, REMOTE_ONLY)))
            record = row(name, mount, allowed=remote if selected else models)
            if selected:
                if routes == 'ambiguous':
                    record['routes'].append(row(name, '/alternate/', route_name='other-runtime')['routes'][0])
                if routes == 'type-conflict':
                    record['config']['type'] = 'openai_compatible'
                ids = models
            else:
                if routes == 'missing' and name == SIBLING:
                    record['routes'][0]['name'] = ALIAS  # Route names are not provider keys.
                ids = ['wrong-' + name + '-model']
            if not selected or routes != 'missing':
                providers.append(record)
            self.endpoints['GET', mount + 'models'] = document({'object': 'list', 'data': [
                {'object': 'model', 'id': item} for item in ids]})
            self.endpoints['POST', mount + 'responses'] = SUCCESS if selected else stream(resp(DECOY))
            self.endpoints['POST', mount + 'chat/completions'] = stream(resp(DECOY))
            blocks.append(f'''  {name}:
    type: openai
    model: {model}
    allowed_models: {json.dumps(local if selected else models)}
    base_url: "{self.provider_url}/unexpected-direct/{name}"
    api_key: {DIRECT_KEY}
    headers:
      X-Fixture-Direct: {DIRECT_HEADER}
''')
        self.endpoints[DISCOVERY] = document({'revision': 1, 'providers': providers})
        self.replies = {self.response_op: deque(rounds)}
        if fault:
            op, status = fault
            headers = {307: (('Location', self.provider_url + '/unexpected-redirect'),),
                       429: (('Retry-After', '0'),)}.get(status, ())
            # The next request would get the healthy default, detecting a replay
            # even if it otherwise looked indistinguishable from a fresh success.
            action = {'discovery': DISCOVERY, 'models': self.models_op, 'responses': self.response_op}[op]
            self.replies.setdefault(action, deque()).append(
                document({'error': {'message': PRIVATE + ' ' + self.token}}, status, headers))
        tag_line = f'  tag: {TAG}\n' if tagged else ''
        config = f'''default_provider: {ALIAS}
provider_discovery: config
providers:
{''.join(blocks)}proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: {json.dumps(list(mounts))}
{tag_line}skills:
  enabled: false
'''
        if role is not None:
            config += f'agents:\n  preferences:\n    developer:\n      allowed_models: {json.dumps(role)}\n'
        self.config.write_text(config, encoding='utf-8')

    def run_cli(self, label, args, expected, *, fail=False, detail=None, wire_model=MODEL):
        result = subprocess.run(
            [self.cli, '--config', self.config, *args], cwd=self.workspace, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', timeout=4,
        )
        output = result.stdout + result.stderr
        assert all(secret not in output for secret in (self.token, DIRECT_KEY, DIRECT_HEADER, PRIVATE, DECOY)), label
        assert list(self.cli.parent.iterdir()) == [self.cli]
        valid_ops = {'discovery': DISCOVERY, 'models': self.models_op, 'responses': self.response_op}
        expected = [[valid_ops[part] for part in path.split()] for path in expected]
        assert [op for op, _, _ in self.trace] in expected, (label, [op for op, _, _ in self.trace], result)
        assert all(not pending for pending in self.replies.values()), (label, 'scripted reply was not consumed')
        assert 'provider sdk adapter' not in output.lower(), (label, output)
        if fail:
            assert result.returncode != 0 and result.stderr.strip() and ANSWER not in output, (label, result)
            if detail:
                assert detail.lower() in output.lower(), (label, output)
        else:
            assert result.returncode == 0, (label, result)
        posts = []
        for op, trusted, raw in self.trace:
            assert trusted, (label, op, 'wrong scoped auth or leaked direct configuration')
            if op[0] == 'GET':
                assert not raw, (label, op, 'unexpected GET payload')
            else:
                body = json.loads(raw)
                assert body['model'] == wire_model and body['stream'] is True, (label, body)
                assert PROMPT in json.dumps(body['input']) and 'messages' not in body, (label, body)
                posts.append(body)
        return result.stdout, posts

    def ask(self, label, *, expected=('discovery responses',), tools='none', role=None,
            fail=False, detail=None, selector=MODEL, wire_model=MODEL, **settings):
        self.configure(role=role, model=wire_model, **settings)
        stdout, posts = self.run_cli(label, ['ask', '--porcelain', '--no-session', '--no-spinner', '--no-search',
            '--skills', 'none', '--approval', 'prompt', '--tools', tools, '-p', ALIAS + ':' + selector,
            *(['@developer'] if role is not None else []), PROMPT], expected, fail=fail, detail=detail,
            wire_model=wire_model)
        if not fail:
            assert stdout.strip() == ANSWER, (label, stdout)
        return posts

    def models(self, label, *, as_json=False, explicit=False, fail=False, **settings):
        self.configure(**settings)
        args = ['models', *(['-p', ALIAS] if explicit else []), *(['--json'] if as_json else [])]
        expected = ('discovery',) if settings.get('routes') == 'missing' else ('discovery models',)
        stdout, _ = self.run_cli(label, args, expected, fail=fail)
        if fail:
            assert not stdout, (label, stdout)
        elif as_json:
            assert [entry['id'] for entry in json.loads(stdout)] == [MODEL], (label, stdout)
        else:
            assert stdout.startswith(f'Available models from {ALIAS}:\n'), (label, stdout)
            assert MODEL in stdout and f'    {ALIAS}:\n' in stdout, (label, stdout)
            assert all(item not in stdout for item in (LOCAL_ONLY, REMOTE_ONLY, 'wrong-')), (label, stdout)


def admission(fx):
    fx.ask('exact alias with untagged caller')
    fx.ask('same alias with Go attribution', tagged=True)
    for routes in ('missing', 'ambiguous', 'type-conflict'):
        fx.ask(routes + ' discovery cannot select an alternate mount', routes=routes,
               expected=('discovery',), fail=True)
    for policy, rules, expected in (
        ('local', (LOCAL_ONLY,), ('', 'discovery')),
        ('remote', (REMOTE_ONLY,), ('discovery',)),
        ('role', (CANONICAL + ':*', SIBLING + ':*'), ('', 'discovery')),
    ):
        fx.ask(policy + ' admission cannot borrow a different profile', **{policy: rules},
               expected=expected, fail=True, detail='allowed_models')
    fx.ask('the exact alias role grant admits the same request', role=(ALIAS + ':' + MODEL,))

    base = 'gpt-5.4'
    selector = base + '-xhigh'
    both = (selector, base)
    config = {'selector': selector, 'wire_model': base, 'tagged': True}
    for policy, restricted in (
        ('local', {'local': (selector,), 'remote': both}),
        ('remote', {'local': both, 'remote': (selector,)}),
        ('role', {'local': both, 'remote': both, 'role': (ALIAS + ':' + selector, CANONICAL + ':' + base)}),
    ):
        expected = ('discovery',) if policy == 'remote' else ('', 'discovery')
        fx.ask(policy + ' also checks the expanded wire model', expected=expected, fail=True,
               **config, **restricted)
    (resolved,) = fx.ask('granting the selector and wire model on the exact alias completes',
                         local=both, remote=both, role=tuple(ALIAS + ':' + model for model in both), **config)
    assert resolved['reasoning']['effort'] == 'xhigh', resolved


def scope_and_selection(fx):
    # A type is not a proxy grant. With no list the proxy handles the named
    # entry, but an explicit empty list, another name, or a direct exception
    # must preserve the named local endpoint and its separate credential.
    args = ['ask', '--porcelain', '--no-session', '--no-search', '--tools', 'none',
            '-p', ALIAS + ':' + MODEL, PROMPT]
    for scope in ('', 'providers: []', 'providers: [openai]', 'direct: [' + ALIAS + ']'):
        fx.configure(tagged=True)
        config = fx.config.read_text(encoding='utf-8')
        listing = f'  providers: {json.dumps(list(fx.mounts))}\n'
        assert listing in config
        config = config.replace(listing, f'  {scope}\n' if scope else '')
        expected = 'discovery responses'
        if scope:
            config = config.replace(f'    headers:\n      X-Fixture-Direct: {DIRECT_HEADER}\n', '')
            fx.bearer = 'Bearer ' + DIRECT_KEY
            fx.response_op = ('POST', '/unexpected-direct/' + ALIAS + '/responses')
            fx.endpoints[fx.response_op] = SUCCESS
            expected = 'responses'
        fx.config.write_text(config, encoding='utf-8')
        stdout, _ = fx.run_cli(scope or 'proxy all', args, [expected])
        assert stdout.strip() == ANSWER

    # An explicit startup override must not inherit the displaced default's
    # effort. A missing default still allows an explicit selection and listing.
    for replacement in ('    model: gpt-5.4-high\n', ''):
        fx.configure()
        config = fx.config.read_text(encoding='utf-8')
        fx.config.write_text(config.replace(f'    model: {MODEL}\n', replacement), encoding='utf-8')
        _, (body,) = fx.run_cli('explicit override', args, ['discovery responses'])
        assert 'effort' not in body.get('reasoning', {})
        fx.trace.clear()
        data, _ = fx.run_cli('live list independent of default', ['models', '--json'], ['discovery models'])
        assert [row['id'] for row in json.loads(data)] == [MODEL]


def failures(fx):
    for phase, status, tagged, expected in (
        ('discovery', 403, True, ('discovery',)),
        ('responses', 429, True, ('discovery responses',)),
        ('responses', 307, False, ('discovery responses',)),
    ):
        fx.ask(f'{phase} HTTP {status} is terminal', tagged=tagged, fault=(phase, status),
               expected=expected, fail=True)
    delta, _ = resp('A partial fixture reply.')
    fx.ask('a stream with no terminal event cannot replay', rounds=(stream([delta], complete=False),), fail=True)
    fx.ask('an independent healthy request completes with the same settings')


def approval(fx):
    target = fx.workspace / 'preserve.txt'
    target.write_bytes(b'Keep this disposable file unchanged.\n')

    def state():
        info = target.stat()
        return target.read_bytes(), info.st_ino, info.st_mtime_ns, info.st_mode

    start = state()
    ident = 'call_' + token_hex(8)
    args = {'path': target.name, 'content': 'This proposal was not approved.\n'}
    proposal = stream(rcall('write_file', args, ident))
    (disabled,) = fx.ask('a provider cannot grant disabled tools', rounds=(proposal,), fail=True)
    assert not disabled.get('tools') and state() == start
    first, follow = fx.ask('an enabled tool still requires approval', tagged=True, tools='write_file',
                           rounds=(proposal,), expected=('discovery responses responses',))
    assert sorted(tool['name'] for tool in first['tools']) == ['manage_workspace', 'write_file']
    call, = [item for item in follow['input'] if item.get('type') == 'function_call']
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert call['call_id'] == receipt['call_id'] == ident and call['name'] == 'write_file'
    assert json.loads(call['arguments']) == args
    assert 'interactive approval required' in receipt['output'].lower(), receipt
    assert state() == start

    # Another proposal during a continuation must not restart discovery or
    # change which scoped provider receives either denial.
    next_ident = 'call_' + token_hex(8)
    next_target = fx.workspace / 'must-not-create.txt'
    next_args = {'path': next_target.name, 'content': 'An unapproved second proposal.\n'}
    next_proposal = stream(rcall('write_file', next_args, next_ident))
    _, after_first, after_second = fx.ask('successive denials stay on one scoped mount', tagged=True,
                                         tools='write_file', rounds=(proposal, next_proposal),
                                         expected=('discovery responses responses responses',))
    for body, denied_id in ((after_first, ident), (after_second, next_ident)):
        denied, = [item for item in body['input'] if item.get('type') == 'function_call_output'
                   and item.get('call_id') == denied_id]
        assert 'interactive approval required' in denied['output'].lower(), denied
    assert state() == start and not os.path.lexists(next_target)

    fx.ask('a throttled tool continuation cannot rediscover or replay', tagged=True, tools='write_file',
           rounds=(proposal,), fault=('responses', 429), expected=('discovery responses responses',), fail=True)
    assert state() == start


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit('supply an absolute path to an executable')
    with egress_sink() as (sink, attempts), Controls() as fx:
        fx.isolate(binary.resolve(strict=True), sink)
        admission(fx)
        scope_and_selection(fx)
        failures(fx)
        approval(fx)
        fx.models('configured default lists only admissible exact-alias rows')
        fx.models('explicit tagged listing reads the selected mount', tagged=True, as_json=True, explicit=True)
        fx.models('missing alias cannot list a canonical or sibling mount', routes='missing', fail=True)
        fx.models('a failed scoped catalog is terminal', fault=('models', 503), fail=True)
        assert not attempts, 'external fallback attempted'
    print('PASS: named OpenAI Responses routing, model authority, terminal failures and approvals (loopback only)')


if __name__ == '__main__':
    main()
