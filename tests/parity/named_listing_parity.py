#!/usr/bin/env python3
"""Cold delegated listing differential: named_listing_parity.py ABS_BINARY go|previous|current.

The same YAML and real loopback payloads are used in each mode. Each case
starts with a new HOME/XDG and only a physical copy of the CLI on PATH; no
SDK, live provider, profile, or ambient model cache is used by standalone
checks. --installed-sdk adds a separate direct-route check in place with
the supplied executable’s existing sibling; the helper is never copied.
"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
from scoped_parity import check_public, public_origin
from scoped_effort_parity import SCOPED_MISS
from named_direct_parity import clone
from opencode_fixture import OC
from test_grok_journey import FixtureHandler, egress_sink


FAMILY = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-parity-token'
PIN = 'quarry-configured-pin-44'
LITERAL = 'quarry-literal-44-high'
PUBLIC_ONLY = 'quarry-public-only-44'
DEPRECATED = 'quarry-retired-44'
LOCAL_ONLY = 'quarry-local-policy-44'
REMOTE_ONLY = 'quarry-discovery-policy-44'
REMOTE_PIN = 'quarry-discovery-pin-44'


@dataclass(frozen=True)
class Profile:
    key: str
    mount: str
    model: str
    available: tuple
    allowed: tuple = ()


A = Profile('opencodelab', '/fixture/team-a', 'deepseek-v4.1-flash',
            ('gpt-6-luna', 'gemini-4-argon', 'deepseek-v4.1-flash', 'quarry-filtered-44'),
            ('deepseek-v4.1-flash', 'gemini-4-argon', 'gpt-6-luna', PIN))
B = Profile('research-desk', '/fixture/team-b', 'future-fixture-44',
            (LITERAL, 'future-fixture-44', 'claude-haiku-5-5', 'quarry-literal-44', DEPRECATED))
CANONICAL = Profile(FAMILY, '/fixture/canonical-trap', 'quarry-canonical-44', ())


def metadata():
    models = {model: {'id': model, 'reasoning_options': [{'type': 'effort', 'values': ['low', 'high']}]}
              for model in (*A.available, *B.available, PIN, PUBLIC_ONLY)}
    models[DEPRECATED]['status'] = 'DePrEcAtEd'
    return {FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': models},
            # The key is a YAML binding selector, not a public metadata family.
            B.key: {'models': {B.model: {'status': 'deprecated'}}}}


@contextmanager
def scoped_peer(selected, seen, errors, constraints):
    def advertised(item):
        row = {'id': item.key, 'family': 'inference', 'routes': [{
            'name': 'mount-' + item.key, 'profile': FAMILY,
            'local_prefix': item.mount + '/',
        }]}
        if item != B:
            row['routes'][0]['websocket'] = False
        if constraints == 'conflict' and item == A:
            row['config'] = {'allowed_models': [A.model, REMOTE_ONLY]}
        elif constraints == 'discovery-only' and item == B:
            row['config'] = {'allowed_models': [B.model, REMOTE_PIN]}
        return row

    class Handler(FixtureHandler):
        def route(self):
            call = self.command, self.path
            seen.append(call)
            try:
                assert self.headers.get_all('Authorization') == [f'Bearer {TOKEN}'], 'scoped auth'
                assert not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding'), 'GET body'
                if call == ('GET', DISCOVERY):
                    self.doc(200, {'revision': 11, 'providers': [advertised(item) for item in (CANONICAL, B, A)]})
                elif call == ('GET', selected.mount + '/models'):
                    assert self.headers.get('X-OpenCode-Client') == 'term-llm', 'scoped client'
                    assert self.headers.get('X-OpenCode-Session', '').strip(), 'scoped session'
                    ids = (A.model, LOCAL_ONLY, REMOTE_ONLY) if constraints == 'conflict' else selected.available
                    self.doc(200, {'data': [{'id': model} for model in (*ids, '')]})
                else:
                    raise AssertionError('unexpected scoped route')
            except AssertionError as exc:
                errors.append((call, str(exc)))
                self.deny()

        do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=2)
            assert not thread.is_alive(), 'scoped peer did not stop'


@contextmanager
def fixture(binary, selected, *, constraints='', mapped=False):
    seen, errors = [], []
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            scoped_peer(selected, seen, errors, constraints) as url, \
            public_origin(metadata()) as (mirror, public), \
            egress_sink() as (sink, blocked):
        cli, env, config, work = clone(Path(directory), binary, sink)
        env['OPENCODE_CATALOG_BASE_URL'] = mirror
        text = f'default_provider: {A.key}\nprovider_discovery: config\nproviders:\n'
        for item in (A, B, CANONICAL):
            text += f'''  {item.key}:
    type: {FAMILY}
    model: {item.model}
    base_url: "{url}/direct-trap/{item.key}"
    api_key: synthetic-local-trap-{item.key}
'''
            allowed = (A.model, LOCAL_ONLY, PIN) if constraints == 'conflict' and item == A else item.allowed
            if allowed:
                text += f'    allowed_models: {json.dumps(allowed)}\n'
            if mapped and item == selected:
                text += f'    models: [{{id: {item.model}, alias: synthetic-mapped}}]\n'
        text += f'''proxy:
  url: "{url}"
  token: "{TOKEN}"
  providers: [{A.key}, {B.key}]
'''
        config.write_text(text, encoding='utf-8')
        config.chmod(0o600)

        def run(*args):
            result = subprocess.run([str(cli), *args], cwd=work, env=env,
                                    stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=8)
            assert TOKEN not in result.stdout + result.stderr, 'synthetic token leaked to output'
            return result

        yield run, seen, public
        assert not blocked, 'external fallback attempted'
        assert not errors, errors
        assert list(cli.parent.iterdir()) == [cli], 'CLI must still be alone in its directory'


def check_scoped(selected, seen, public):
    assert seen == [('GET', DISCOVERY), ('GET', selected.mount + '/models')], seen
    check_public(public, TOKEN)
    assert 'synthetic-local-trap-' not in str(public[0][2]), 'local credential sent to public mirror'


def ids_in(stdout, selected, as_json):
    if as_json:
        rows = json.loads(stdout)
        assert isinstance(rows, list)
        return [row['id'] for row in rows]
    header = f'Available models from {selected.key}:\n\n'
    assert stdout.startswith(header), stdout
    table, _, _ = stdout.removeprefix(header).partition('\n\n')
    return [row.strip().split()[0] for row in table.splitlines()]


def live(binary, mode, selected, *, as_json=True, constraints=''):
    label = constraints or ('JSON' if as_json else 'plain')
    with fixture(binary, selected, constraints=constraints) as (run, seen, public):
        proc = run('models', '-p', selected.key, *(['--json'] if as_json else []))
        if mode == 'previous':
            assert proc.returncode == 1 and not proc.stdout and 'model discovery failed' in proc.stderr, proc
            assert not seen and not public, (seen, public)
            print(f'OK previous {selected.key} {label}: live listing failed before fixture HTTP (SDK absent)')
            return

        assert proc.returncode == 0, proc
        check_scoped(selected, seen, public)
        ids = ids_in(proc.stdout, selected, as_json)
        if constraints == 'conflict':
            # Go's local explicit allowlist overrides remote hints. Blood
            # preserves its existing intersection on scoped authority.
            expected = (A.model, LOCAL_ONLY, PIN) if mode == 'go' else (A.model,)
        elif constraints == 'discovery-only':
            expected = (B.model, REMOTE_PIN)
        else:
            expected = A.allowed if selected == A else tuple(m for m in B.available if m != DEPRECATED)
        assert len(ids) == len(expected) and set(ids) == set(expected), (ids, expected)
        print(f'OK {mode} {selected.key} {label}: discovery + GET {selected.mount}/models; IDs {", ".join(sorted(ids))}')


def stale(binary, mode):
    with fixture(binary, A) as (run, seen, public):
        proc = run('models', '-p', A.key, '--stale', '--json')
        if mode == 'go':
            assert proc.returncode != 0 and not proc.stdout and '--stale is only supported for Gemini' in proc.stderr, proc
            # Go initializes proxy config before rejecting provider-specific --stale.
            assert seen in ([], [('GET', DISCOVERY)]) and not public, (seen, public)
            print('OK go --stale: Gemini-only; no scoped model fetch')
        else:
            assert proc.returncode == 0, proc
            ids = ids_in(proc.stdout, A, True)
            assert len(ids) == len(A.allowed) and set(ids) == set(A.allowed), ids
            assert not seen and not public, (seen, public)
            print(f'OK {mode} --stale: local configured IDs only; no provider HTTP')


def candidate_boundaries(binary):
    with fixture(binary, A) as (run, seen, public):
        proc = run('models', '-p', A.key, '--refresh')
        assert proc.returncode == 1 and not proc.stdout and '--refresh' in proc.stderr, proc
        assert not seen and not public, (seen, public)
        print('OK current gap: unsupported refresh before HTTP')
        # A real authorized catalog can contain pinned-family IDs. Reading it
        # must not install a new inference encoder or grant via metadata.
        listing = run('models', '--provider=' + A.key, '--json')
        assert listing.returncode == 0 and A.model in ids_in(listing.stdout, A, True), listing
        check_scoped(A, seen, public)
        seen.clear()
        public.clear()
        proc = run('ask', '--text', '--no-session', '--skills', 'none', '--no-search',
                   '--tools', 'none', '-p', f'{A.key}:{A.model}', 'Check the synthetic pin.')
        assert proc.returncode == 1 and not proc.stdout and 'could not launch the provider SDK adapter' in proc.stderr, proc
        assert not seen and not public, (seen, public)
        print('OK current gap: a listed pinned-family ID still requires the SDK for named inference')
    with fixture(binary, A, mapped=True) as (run, seen, public):
        proc = run('models', '-p', A.key, '--json')
        assert proc.returncode == 1 and not proc.stdout and 'model discovery failed' in proc.stderr, proc
        assert not seen and not public, (seen, public)
        print('OK current gap: structured mapping needs the SDK before any request')


def pin_is_display_only(binary, mode):
    with fixture(binary, A) as (run, seen, public):
        if mode == 'current':
            # Keep this one HOME warm on purpose: seeing a display pin in a
            # real listing must not authorize the next process to infer.
            listing = run('models', '-p', A.key, '--json')
            assert listing.returncode == 0 and PIN in ids_in(listing.stdout, A, True), listing
            check_scoped(A, seen, public)
            seen.clear()
            public.clear()
        proc = run('ask', '--text', '--no-session', '--skills', 'none', '--no-search',
                   '--tools', 'none', '-p', f'{A.key}:{PIN}', 'Check the synthetic configured pin.')
        assert proc.returncode == 1 and not proc.stdout and json.loads(proc.stderr) == SCOPED_MISS, proc
        assert seen == [('GET', DISCOVERY), ('GET', A.mount + '/models')] and not public, (seen, public)
        print(f'OK {mode} configured listing pin: absent from scoped live catalog, no inference request')


def direct_refresh(binary, mode, installed=False):
    # This mapped direct configuration belongs to the pre-existing SDK path,
    # not the named delegation gate. Never copy or create a sibling. An
    # explicitly requested installed-pair probe is separate from standalone.
    if installed:
        assert binary.with_name('term-llm-provider-sdk').is_file()
    with OC(binary) as fx, public_origin({}) as (mirror, public):
        assert list(fx.binary.parent.iterdir()) == [fx.binary] and not fx.binary.samefile(binary)
        fx.env.update(PATH=str(fx.binary.parent), OPENCODE_CATALOG_BASE_URL=mirror)
        fx.catalog = {'data': [{'id': B.model}]}
        fx.config.write_text(f'''default_provider: {B.key}
provider_discovery: config
providers:
  {B.key}:
    type: {FAMILY}
    model: {B.model}
    models: [{{id: {B.model}, alias: direct-trial}}]
    base_url: "{fx.url}/v1"
    api_key: {TOKEN}
''', encoding='utf-8')
        fx.config.chmod(0o600)
        cli = binary if installed else fx.binary
        result = subprocess.run([cli, 'models', '-p', B.key, '--refresh', '--json'],
                                cwd=fx.root, env=fx.env, stdin=subprocess.DEVNULL,
                                text=True, capture_output=True, timeout=8)
        assert TOKEN not in result.stdout + result.stderr and not public
        if installed:
            assert result.returncode == 0 and ids_in(result.stdout, B, True) == [B.model], result
            assert [(r['method'], r['path']) for r in fx.requests] == [('GET', '/v1/models')]
            assert fx.requests[0]['headers'].get('authorization') == 'Bearer ' + TOKEN
            print(f'OK {mode} installed sibling: mapped direct --refresh reached only the direct model GET')
        else:
            assert result.returncode == 1 and not result.stdout and not fx.requests
            assert 'model discovery failed' in result.stderr and '--refresh' not in result.stderr, result
            print(f'OK {mode} standalone: mapped direct --refresh kept the existing SDK path')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, metavar='ABS_BINARY')
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    parser.add_argument('--installed-sdk', action='store_true',
                        help='also check the supplied Blood executable with its existing SDK sibling in place')
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    for selected in (A, B):
        live(args.binary, args.mode, selected)
    live(args.binary, args.mode, B, as_json=False)
    live(args.binary, args.mode, A, constraints='conflict')
    live(args.binary, args.mode, B, constraints='discovery-only')
    stale(args.binary, args.mode)
    if args.mode != 'go':
        pin_is_display_only(args.binary, args.mode)
        direct_refresh(args.binary, args.mode)
        if args.installed_sdk:
            direct_refresh(args.binary, args.mode, installed=True)
    if args.mode == 'current':
        candidate_boundaries(args.binary)


if __name__ == '__main__':
    main()
