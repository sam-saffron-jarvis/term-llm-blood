#!/usr/bin/env python3
"""Exercise delegated OpenCode Go model listing from a CLI-only physical copy."""

import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from scoped_parity import check_public, public_origin
from opencode_tls_fixture import scoped_tls
from test_grok_journey import FixtureHandler, egress_sink


FAMILY = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
DEFAULT = 'design-catalog'
OTHER = 'research-catalog'


class ListingJourney(Fixture):
    def __init__(self, source, sink, selected, *, tag=''):
        super().__init__()
        self.source, self.sink, self.selected, self.tag = source, sink, selected, tag
        self.trace = []
        nonce = token_hex(8)
        self.mounts = {key: f'/delegate/{nonce}/{key}' for key in (DEFAULT, OTHER, FAMILY)}
        self.live = [f'{nonce}-a-base', f'{nonce}-a-base-high', f'{nonce}-z']
        self.allowed = f'{nonce}-team-model'
        self.pin = f'{nonce}-team-configured'
        self.denied = f'{nonce}-team-denied'
        self.deprecated = f'{nonce}-deprecated'
        self.public_only = f'{nonce}-public-only'
        self.rows = {
            DEFAULT: [self.live[2], self.deprecated, ' ', self.live[1], self.live[0]],
            OTHER: [self.live[0], self.denied, self.allowed],
        }
        self.metadata = {FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': {
            self.live[0]: {'reasoning_options': [{'type': 'effort', 'values': ['high']}]},
            self.live[1]: {'name': 'An actual, literal suffix ID'},
            self.deprecated: {'status': 'DePreCaTeD'},
            self.public_only: {'name': 'Not available on either scope'},
        }}}
        self.discovered_allowed = [self.allowed, self.pin, self.denied]

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + token_hex(32)
        self.bearer = self.token + ('.' + self.tag if self.tag else '')
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.assert_only_cli()
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.env.pop('TERM_LLM_CONFIG')
        self.env.update(PATH=str(bindir), NO_COLOR='1')
        self.config.write_text(f'''\
default_provider: {DEFAULT}
provider_discovery: config
providers:
  {DEFAULT}:
    type: {FAMILY}
    model: {self.live[0]}
    base_url: "{self.provider_url}/unexpected-direct/{DEFAULT}"
  {OTHER}:
    type: {FAMILY}
    model: {self.allowed}
    base_url: "{self.provider_url}/unexpected-direct/{OTHER}"
    allowed_models: {json.dumps([self.allowed, self.pin])}
proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{DEFAULT}, {OTHER}]
{f'  tag: {self.tag}' if self.tag else ''}
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def assert_only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'helper must be physically absent'

    def _handler(self):
        fx = self

        class Handler(FixtureHandler):
            def route(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    assert self.command == 'GET', 'model listing must issue only GETs'
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'wrong bearer'
                    assert not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding')
                    if self.path == DISCOVERY:
                        providers = []
                        for key, mount in fx.mounts.items():
                            hints = {'type': FAMILY}
                            route = {'name': key, 'profile': FAMILY, 'local_prefix': mount + '/'}
                            if key == OTHER:
                                hints['allowed_models'] = fx.discovered_allowed
                                route['websocket'] = False
                            providers.append({'id': key, 'family': 'inference', 'config': hints,
                                              'routes': [route]})
                        self.doc(200, {'revision': 1, 'providers': providers})
                        return
                    assert self.path == fx.mounts[fx.selected] + '/models', 'unexpected or wrong profile mount'
                    assert self.headers.get('X-OpenCode-Client') == 'term-llm', 'missing client attribution'
                    assert self.headers.get('X-OpenCode-Session', '').strip(), 'missing session attribution'
                    self.doc(200, {'data': [{'id': model} for model in fx.rows[fx.selected]]})
                except AssertionError as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

        return Handler

    def models(self, mirror, *, name=None, as_json=True, stale=False):
        args = [self.binary, 'models']
        if name is not None:
            args.extend(['-p', name])
        if as_json:
            args.append('--json')
        if stale:
            args.append('--stale')
        result = subprocess.run(args, cwd=self.workspace, stdin=subprocess.DEVNULL,
                                env={**self.env, 'OPENCODE_CATALOG_BASE_URL': mirror},
                                capture_output=True, encoding='utf-8', timeout=12)
        self.assert_clean()
        self.assert_only_cli()
        assert self.token not in result.stdout + result.stderr, 'caller token leaked'
        return result


def live_listing(source, *, selected, name=None, as_json=True, tag=''):
    with egress_sink() as (sink, blocked), ListingJourney(source, sink, selected, tag=tag) as fx, \
            public_origin(fx.metadata) as (mirror, public):
        result = fx.models(mirror, name=name, as_json=as_json)
        assert not blocked, ('unexpected external fallback', blocked)
        assert result.returncode == 0, (selected, fx.trace, result.stderr)
        assert fx.trace == [('GET', DISCOVERY), ('GET', fx.mounts[selected] + '/models')], fx.trace
        check_public(public, fx.token)
        if as_json:
            ids = [row['id'] for row in json.loads(result.stdout)]
            assert ids == fx.live, (ids, result.stdout)
        else:
            heading, _, listing = result.stdout.partition(':\n\n')
            assert heading == f'Available models from {selected}', result.stdout
            models, _, guide = listing.partition('\nTo use a model, add to your config:\n')
            ids = [line.split()[0] for line in models.splitlines() if line.strip()]
            assert ids == [fx.allowed, fx.pin], (ids, result.stdout)
            assert f'    {selected}:\n' in guide, guide


def proxy_all_listing(source):
    # No configured model, no explicit provider list, an HTTPS file token
    # and a mount whose route name differs from the selected provider ID.
    model = 'trial-' + token_hex(6)
    metadata = {FAMILY: {'models': {model: {}}}}
    with scoped_tls(source) as fx, public_origin(metadata) as (mirror, public):
        assert list(fx.binary.parent.iterdir()) == [fx.binary] and not fx.binary.samefile(source)
        fx.env.update(PATH=str(fx.binary.parent), OPENCODE_CATALOG_BASE_URL=mirror)
        secret = 'sk-tlp-' + token_hex(32)
        token = fx.config.parent / 'fixture-token'
        token.touch(mode=0o600)
        token.write_text(secret + '\n', encoding='ascii')
        fx.token = secret + '.trial'
        provider, = fx.discovery['providers']
        provider['id'] = OTHER
        route, = provider['routes']
        route['name'] = 'custom-mount'
        fx.catalog = {'data': [{'id': model}]}
        fx.config.write_text(f'''default_provider: {OTHER}
provider_discovery: config
providers:
  {OTHER}:
    type: {FAMILY}
    models: [config-only]
proxy:
  url: "{fx.url}"
  token: "{token.as_uri()}"
  tag: trial
''', encoding='utf-8')
        result = fx.run('models', '--provider', OTHER, '--json')
        assert secret not in result.stdout + result.stderr and secret not in str(public)
        assert result.returncode == 0, result.stderr
        assert [row['id'] for row in json.loads(result.stdout)] == [model]
        assert [(row['method'], row['path']) for row in fx.requests] == [
            ('GET', DISCOVERY), ('GET', route['local_prefix'] + 'models')]
        assert all(row['headers'].get('authorization') == 'Bearer ' + fx.token for row in fx.requests)
        check_public(public, secret)


def stale_listing(source):
    with egress_sink() as (sink, blocked), ListingJourney(source, sink, OTHER) as fx, \
            public_origin(fx.metadata) as (mirror, public):
        result = fx.models(mirror, name=OTHER, stale=True)
        assert not fx.trace and not public and not blocked, (fx.trace, public, blocked)
        assert result.returncode == 0, result.stderr
        assert [row['id'] for row in json.loads(result.stdout)] == [fx.allowed, fx.pin], result.stdout


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    live_listing(source, selected=DEFAULT)
    live_listing(source, selected=OTHER, name=OTHER, as_json=False, tag='catalog.test_lane')
    proxy_all_listing(source)
    stale_listing(source)
    print('PASS: standalone scoped OpenCode Go JSON and plain catalogs, and local stale listing (loopback only)')
