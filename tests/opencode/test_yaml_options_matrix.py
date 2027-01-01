#!/usr/bin/env python3
"""Cross-check supported OpenCode Go options against the same scoped route policy."""

from itertools import product
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time

sys.dont_write_bytecode = True
from opencode_tls_fixture import scoped_tls
from opencode_fixture import answer, resp
from test_scoped_controls import Catalog


NAME = 'opencode-go'
BASE = 'Mosaic-84-Lab'
LITERAL = BASE + '-high'
SELECTED = BASE.lower() + '-HiGH'
STATIC = 'mosaic-84-config-only'
PROMPT = 'Return the synthetic matrix marker.'
REPLY = 'Scoped matrix marker.'
TAG = 'WaveB8j_lab.2-west'
DIRECT_KEY = 'unused-synthetic-b8j-direct-key'
PRIVATE_ERROR = 'synthetic-private-refusal'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SCOPED = ('GET', '/fixture/oc/models')
PUBLIC = ('GET', '/metadata/api.json')
CHAT = ('POST', '/fixture/oc/chat/completions')
RESPONSES = ('POST', '/fixture/oc/responses')


class Matrix:
    def __init__(self, fixture, public, trap, deadline):
        self.f = fixture
        self.public = public
        self.trap = trap
        self.deadline = deadline
        self.token = 'sk-tlp-' + secrets.token_hex(32)
        self.token_file = fixture.config.parent / 'b8j-synthetic-token'
        self.token_file.touch(mode=0o600)
        self.token_file.write_text(self.token + '\r\n', encoding='ascii')
        self.hidden = (self.token, self.token_file.as_uri(), str(self.token_file), DIRECT_KEY, PRIVATE_ERROR)
        self.sessions = set()
        fixture.env.update(PATH=str(fixture.binary.parent), OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata',
                           NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            fixture.env[name] = fixture.env[name.lower()] = trap.origin
        # Same public data in both positive cases. The scoped response alone
        # decides whether the literal wins or the base's effort is eligible.
        public.body = json.dumps({NAME: {'models': {
            BASE: {'id': BASE, 'provider': {'npm': '@ai-sdk/openai-compatible'}, 'limit': {'output': 840},
                   'reasoning_options': [{'type': 'effort', 'values': [' HIGH ', 'low']}]},
            LITERAL: {'id': LITERAL, 'provider': {'endpoint': trap.origin + '/decoy/responses',
                                                'npm': '@ai-sdk/openai-compatible'},
                      'limit': {'output': 1950}},
            STATIC: {'id': STATIC, 'provider': {'npm': '@ai-sdk/openai'}},
        }}}).encode()

    def configure(self, options, local, delegated, available):
        models, tagged, file_ref = options
        self.f.token = self.token + ('.' + TAG if tagged else '')
        value = self.token_file.as_uri() if file_ref else self.token
        models_field = f'    models: {json.dumps([BASE, LITERAL, STATIC])}\n' if models else ''
        tag_field = f'  tag: {TAG}\n' if tagged else ''
        self.f.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
  {NAME}:
    type: {NAME}
    model: {BASE}
    base_url: "{self.trap.origin}/direct-trap"
    api_key: "{DIRECT_KEY}"
{models_field}    allowed_models: {json.dumps(local)}
proxy:
  url: "{self.f.url}"
  token: "{value}"
  providers: [{NAME}]
{tag_field}''', encoding='utf-8')
        self.f.config.chmod(0o600)
        self.f.discovery['providers'][0]['config'] = {'type': NAME, 'allowed_models': delegated}
        self.f.catalog = {'data': [{'id': model} for model in available]}

    def ask(self, options, label, expected, *, selected=SELECTED, local=(SELECTED, BASE),
            delegated=(SELECTED, BASE), available=(BASE,), public=True, error=None, status=None):
        self.configure(options, local, delegated, available)
        self.f.requests.clear()
        self.f.posts.clear()
        self.public.requests.clear()
        self.trap.requests.clear()
        streamed = resp if RESPONSES in expected else answer
        backup = streamed(REPLY)
        refusal = (status, 'application/json', json.dumps({'error': {
            'message': f'{PRIVATE_ERROR} {self.token}',
        }}).encode()) if status else None
        self.f.turns[:] = [refusal or backup] + ([backup] if refusal else [])
        initial = self.f.turns[:]
        timeout = min(5, self.deadline - time.monotonic())
        assert timeout > 0, 'matrix exhausted its fixture deadline'
        result = subprocess.run(
            [self.f.binary, 'ask', '--text', '--no-spinner', '--no-session', '--no-search',
             '--tools', 'none', '--skills', 'none', '--approval', 'prompt', '--max-output-tokens', '3000',
             '-p', f'{NAME}:{selected}', PROMPT], cwd=self.f.root, env=self.f.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
        )
        scope = (options, label)
        outcome = result.stdout + result.stderr
        assert not any(marker in outcome for marker in self.hidden), (scope, 'private value in output')
        trace = tuple((req['method'], req['path']) for req in self.f.requests)
        assert trace == tuple(expected), (scope, trace, result)
        assert 'could not launch the provider SDK adapter' not in outcome, scope
        assert not self.trap.requests, (scope, 'used unscoped destination or attempted external fallback')
        assert [(m, p) for m, p, _, _ in self.public.requests] == ([PUBLIC] if public else []), scope
        for _, _, headers, body in self.public.requests:
            assert body == b'' and not ({'authorization', 'proxy-authorization', 'cookie', 'x-api-key',
                                         'x-goog-api-key', 'session_id'} & headers.keys()), scope
            assert not any(k.startswith(('x-opencode-', 'x-term-llm-proxy')) for k in headers), scope
            assert not any(marker in json.dumps(headers) for marker in (*self.hidden, PROMPT)), scope
        for req in self.f.requests:
            assert req['headers'].get('authorization') == 'Bearer ' + self.f.token, (scope, req['path'])
            assert DIRECT_KEY not in json.dumps(req['headers']), scope
            assert not any(marker in json.dumps(req['body']) for marker in self.hidden), scope
            if req['method'] == 'GET':
                assert req['body'] is None
        if error is None:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (scope, result)
            assert not self.f.turns
        else:
            assert result.returncode != 0 and not result.stdout and error in result.stderr, (scope, result)
            assert self.f.turns == (initial[1:] if refusal else initial), (scope, 'unexpected inference or retry')
        if self.f.posts:
            req, = self.f.posts
            headers = req['headers']
            scoped_headers = self.f.requests[1]['headers']
            sid = headers.get('x-opencode-session', '').strip()
            assert headers.get('x-opencode-client') == scoped_headers.get('x-opencode-client') == 'term-llm', scope
            assert sid and scoped_headers.get('x-opencode-session') == sid and sid not in self.sessions, scope
            self.sessions.add(sid)
            body = req['body']
            assert body['stream'] is True, scope
            if RESPONSES in expected:
                assert body['model'] == SELECTED and body['max_output_tokens'] == 1950, (scope, body)
                assert body['store'] is False and 'previous_response_id' not in body, scope
                assert 'reasoning' not in body and 'reasoning_effort' not in body and 'messages' not in body, scope
                user, = [item for item in body['input'] if item.get('role') == 'user']
                assert user['content'] == PROMPT, (scope, user)
            else:
                assert body['model'] == BASE and body['max_tokens'] == 840, (scope, body)
                assert body.get('reasoning_effort') == 'high' and 'reasoning' not in body and 'input' not in body, scope
                user, = [item for item in body['messages'] if item.get('role') == 'user']
                assert user['content'] == PROMPT, (scope, user)

    def run(self, options):
        catalog = (DISCOVERY, SCOPED)
        self.ask(options, 'literal takes precedence despite matching base', (*catalog, RESPONSES),
                 local=(SELECTED,), delegated=(SELECTED,), available=(BASE, LITERAL))
        self.ask(options, 'same selector resolves advertised effort if literal absent', (*catalog, CHAT))
        # The two current authorities are independent; neither can waive the
        # other's exact policy, for either the launch identity or the wire ID.
        self.ask(options, 'local launch case mismatch', (), local=(LITERAL, BASE),
                 public=False, error='allowed_models')
        self.ask(options, 'delegated launch case mismatch', (DISCOVERY,), delegated=(LITERAL, BASE),
                 public=False, error='allowed_models')
        self.ask(options, 'local wire case mismatch', catalog, local=(SELECTED, BASE.lower()),
                 error='allowed_models')
        self.ask(options, 'delegated wire case mismatch', catalog, delegated=(SELECTED, BASE.lower()),
                 error='allowed_models')
        if all(options):
            # Change only the bytes in this private fixture file. The valid
            # prefix must not be accepted as the complete scoped bearer.
            try:
                self.token_file.write_bytes(self.token.encode('ascii') + b'\x00invalid\r\n')
                self.ask(options, 'embedded NUL in scoped bearer', (), public=False,
                         error='cannot open delegated OpenCode Go route')
            finally:
                self.token_file.write_text(self.token + '\r\n', encoding='ascii')
            # A previously trusted fixture certificate is not an enduring
            # grant. The same file-backed configuration must stop at TLS if
            # the next launch has no trust anchor; no SDK or direct retry.
            bundle = self.f.env.pop('SSL_CERT_FILE')
            try:
                self.ask(options, 'untrusted scope certificate', (), public=False, error='discovery')
            finally:
                self.f.env['SSL_CERT_FILE'] = bundle
            self.ask(options, 'configured/public model not in scoped catalog', catalog, selected=STATIC,
                     local=(STATIC,), delegated=(STATIC,), public=False, error='not available')
            self.ask(options, 'HTTP refusal after inference dispatch is terminal', (*catalog, CHAT),
                     error='429', status=429)


def check(binary):
    deadline = time.monotonic() + 70
    with scoped_tls(binary) as fixture, Catalog().listen() as public, Catalog().listen() as trap:
        assert not fixture.binary.samefile(binary) and not fixture.binary.is_symlink()
        matrix = Matrix(fixture, public, trap, deadline)
        for options in product((False, True), repeat=3):
            matrix.run(options)
        assert list(fixture.binary.parent.iterdir()) == [fixture.binary]


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('PASS: eight Go option combinations retain exact scoped routing and terminal model policy')
