#!/usr/bin/env python3
"""Named OpenCode Go listing authority and terminal failures on disposable peers."""

from copy import deepcopy
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from test_grok_journey import egress_sink


FAMILY = 'opencode-go'
NAME = 'local-lab'
NEIGHBOR = 'local-lab-two'
TAG = 'listing_boundary.one'
DISCOVERY = '/_proxy/client/v2/providers'
PUBLIC = '/catalog/api.json'
REDIRECT = '/wrong-target/models'
PRIVATE = 'synthetic-peer-diagnostic'
DIRECT = 'synthetic-unused-direct-key'
LOCAL_HEADER = 'synthetic-unused-direct-header'
BASE = 'atlas-fixture-44'
LITERAL = BASE + '-high'
LOCAL_ONLY = 'lantern-fixture-44'
REMOTE_ONLY = 'paper-fixture-44'
MIRROR_ONLY = 'unlisted-fixture-44'
PIN = 'unavailable-fixture-44'
DEPRECATED = 'deprecated-fixture-44'
DECOY = 'alternate-fixture-44'
LOCAL = (BASE, LITERAL, LOCAL_ONLY, PIN, DEPRECATED)
REMOTE = (BASE, LITERAL, REMOTE_ONLY, MIRROR_ONLY, PIN, DEPRECATED, BASE.upper())
LIVE = (REMOTE_ONLY, LITERAL, BASE.upper(), LOCAL_ONLY, DEPRECATED, BASE, BASE)


class CatalogPeer(Fixture):
    def __init__(self, source, sink):
        super().__init__()
        self.source, self.sink = source, sink

    def _setup(self, root):
        super()._setup(root)
        bindir = root / 'standalone'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(self.source, self.cli)
        assert not self.cli.is_symlink() and not self.cli.samefile(self.source)
        self.token = 'sk-tlp-' + token_hex(32)
        self.mounts = {key: f'/fixture/{token_hex(6)}/' for key in (NAME, NEIGHBOR, FAMILY)}
        self.env.update(PATH=str(bindir), OPENCODE_CATALOG_BASE_URL=self.provider_url + '/catalog',
                        NO_PROXY='127.0.0.1', no_proxy='127.0.0.1', NO_COLOR='1')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.configure()

    def configure(self, *, enabled=True, local=LOCAL, remote=REMOTE):
        def row(key, allowed):
            return {'id': key, 'family': 'inference', 'config': {'type': FAMILY,
                    **({'allowed_models': list(allowed)} if allowed is not None else {})},
                    'routes': [{'name': key + '-route', 'profile': FAMILY,
                                'local_prefix': self.mounts[key], 'websocket': False}]}

        self.document = {'revision': 1, 'providers': [row(NAME, remote),
                         row(NEIGHBOR, (DECOY,)), row(FAMILY, (DECOY,))]}
        self.live = {'data': [{'id': value} for value in LIVE]}
        ids = set(LIVE) | {MIRROR_ONLY, PIN, DECOY}
        self.public = {FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': {
            value: {'id': value, 'status': 'deprecated' if value == DEPRECATED else 'active',
                    'reasoning_options': [{'type': 'effort', 'values': ['high', 'low']}]}
            for value in ids}}}
        self.faults = {}
        self.model_path = self.mounts[NAME] + 'models'
        self.bearer = 'Bearer ' + self.token + '.' + TAG
        self.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
  {NAME}:
    type: {FAMILY}
    enabled: {json.dumps(enabled)}
    model: {BASE}
    base_url: "{self.provider_url}/unexpected-direct"
    api_key: "{DIRECT}"
    headers:
      X-Fixture-Local: {LOCAL_HEADER}
''' + (f'    allowed_models: {json.dumps(local)}\n' if local is not None else '') + f'''  {NEIGHBOR}:
    type: {FAMILY}
    model: {DECOY}
  {FAMILY}:
    type: {FAMILY}
    model: {DECOY}
proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  tag: {TAG}
  providers: [{NAME}, {NEIGHBOR}, {FAMILY}]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def dispatch(self):
                path = self.path
                fx.trace.append((self.command, path))
                auth = self.headers.get_all('Authorization')
                leaked = any(header in self.headers for header in (
                    'Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Goog-Api-Key', 'X-Fixture-Local'))
                clean_get = self.command == 'GET' and not leaked and not (
                    self.headers.get('Content-Length') or self.headers.get('Transfer-Encoding'))
                if path == PUBLIC:
                    clean_get = clean_get and not (auth or self.headers.get('X-OpenCode-Client')
                                                   or self.headers.get('X-OpenCode-Session'))
                else:
                    clean_get = clean_get and auth == [fx.bearer]
                if not clean_get:
                    fx._record_error('unexpected method, body, credential or attribution')
                    status, doc, headers = 403, {}, ()
                elif path in fx.faults:
                    # A repeated GET sees the normal successful response; it
                    # cannot accidentally mask a retry of a terminal failure.
                    status, doc, headers = fx.faults.pop(path)
                elif path == DISCOVERY:
                    status, doc, headers = 200, fx.document, ()
                elif path == PUBLIC:
                    status, doc, headers = 200, fx.public, ()
                elif path == fx.model_path:
                    status, doc, headers = 200, fx.live, ()
                elif path in (REDIRECT, *(mount + 'models' for mount in fx.mounts.values())):
                    status, doc, headers = 200, {'data': [{'id': DECOY}]}, ()
                else:
                    status, doc, headers = 403, {}, ()
                raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                for key, value in headers:
                    self.send_header(key, value)
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(raw)

            do_GET = do_POST = do_CONNECT = do_HEAD = do_OPTIONS = dispatch
            do_PUT = do_PATCH = do_DELETE = do_TRACE = dispatch

        return Peer

    def invoke(self, *args):
        self.trace = []
        result = subprocess.run([self.cli, *args], cwd=self.workspace, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=7)
        self.assert_clean()
        assert list(self.cli.parent.iterdir()) == [self.cli]
        assert not any(secret in result.stdout + result.stderr for secret in (
            self.token, DIRECT, LOCAL_HEADER, PRIVATE)), 'private fixture data escaped'
        return result

    def trace_is(self, paths):
        # Public metadata is optional and cannot select a mount. Permit it
        # on a valid binding even if the scoped request subsequently fails.
        scoped = [event for event in self.trace if event != ('GET', PUBLIC)]
        assert scoped == [('GET', path) for path in paths], self.trace
        assert self.trace.count(('GET', PUBLIC)) <= (1 if self.model_path in paths else 0), self.trace

    def models(self, *args):
        return self.invoke('models', '-p', NAME, '--json', *args)

    def failure(self, label, *paths):
        result = self.models()
        self.trace_is(paths)
        assert result.returncode != 0 and not result.stdout and result.stderr.strip(), (label, result)
        if paths:
            assert 'provider sdk adapter' not in result.stderr.lower(), (label, result.stderr)

    def rows(self, *args):
        result = self.models(*args)
        assert result.returncode == 0, (self.trace, result)
        return json.loads(result.stdout)

    def ids(self, *args):
        return [row['id'] for row in self.rows(*args)]


def run(source):
    with egress_sink() as (sink, attempts), CatalogPeer(source, sink) as fx:
        original = deepcopy(fx.document)
        for label in ('missing key', 'different type', 'duplicate key'):
            fx.document = deepcopy(original)
            if label == 'missing key':
                del fx.document['providers'][0]
            elif label == 'different type':
                fx.document['providers'][0]['config']['type'] = 'openai'
            else:
                fx.document['providers'].append(deepcopy(fx.document['providers'][0]))
            fx.failure(label, DISCOVERY)
        fx.document = original

        for path, expected in ((DISCOVERY, (DISCOVERY,)),
                               (fx.model_path, (DISCOVERY, fx.model_path))):
            for status in (401, 429, 503):
                fx.faults[path] = (status, {'error': PRIVATE}, ())
                fx.failure(f'{path}: HTTP {status}', *expected)
                assert not fx.faults, 'the attempted request did not see its scripted fault'
            fx.faults[path] = (302, {}, (('Location', fx.provider_url + REDIRECT),))
            fx.failure(f'{path}: redirect must not be followed', *expected)
            fx.faults[path] = (200, b'{"data":[', ())
            fx.failure(f'{path}: malformed document', *expected)

        rows = fx.rows()
        fx.trace_is((DISCOVERY, fx.model_path))
        ids = [row['id'] for row in rows]
        base, = [row for row in rows if row['id'] == BASE]
        assert base.get('reasoning_efforts') == ['high'], base
        # An explicitly allowed pin can reappear even if its scoped metadata
        # says deprecated; it is not reintroduced by the public mirror alone.
        assert set(ids) == {BASE, LITERAL, PIN, DEPRECATED} and len(ids) == 4, ids

        # A public hint does not turn a scoped literal sibling into a
        # locally allowed model. The converse does not expose its base.
        for allowed in (BASE, LITERAL):
            fx.configure(local=(allowed,), remote=(BASE, LITERAL))
            assert fx.ids() == [allowed]
            fx.trace_is((DISCOVERY, fx.model_path))

        fx.configure(local=(LOCAL_ONLY,), remote=(REMOTE_ONLY,))
        assert fx.ids() == [], 'a disjoint model policy must expose no IDs'
        fx.trace_is((DISCOVERY, fx.model_path))

        fx.configure(local=None, remote=(BASE, LITERAL, PIN))
        assert set(fx.ids()) == {BASE, LITERAL, PIN}, 'only explicitly allowed discovery pins may appear'
        fx.trace_is((DISCOVERY, fx.model_path))

        # An explicit empty list allows all scoped live IDs, but unlike an
        # omitted field it does not import display-only pins from discovery.
        fx.configure(local=(), remote=(BASE, LITERAL, PIN))
        assert fx.ids() == [BASE, LITERAL]
        fx.trace_is((DISCOVERY, fx.model_path))

        fx.configure(local=None, remote=None)
        unrestricted = set(LIVE) - {BASE.upper()}
        fx.live = {'data': [{'id': value} for value in LIVE if value in unrestricted]}
        fx.faults[PUBLIC] = (503, {'error': PRIVATE}, ())
        ids = fx.ids()
        fx.trace_is((DISCOVERY, fx.model_path))
        assert not fx.faults, 'the public peer did not see its scripted fault'
        assert set(ids) == unrestricted, ids

        ids = fx.ids()
        fx.trace_is((DISCOVERY, fx.model_path))
        # No policy dependency: an unrestricted profile still cannot gain
        # IDs merely from public metadata or synthesized reasoning options.
        assert set(ids) == unrestricted - {DEPRECATED}, ids

        # Bad optional metadata settings cannot block availability. The
        # malformed escape also fails after preparing part of the URL: no
        # partial request, alternate public origin or direct retry is valid.
        mirror = fx.env['OPENCODE_CATALOG_BASE_URL']
        for bad in ('not-a-url', mirror + '/bad%zz'):
            fx.env['OPENCODE_CATALOG_BASE_URL'] = bad
            rows = fx.rows()
            assert {row['id'] for row in rows} == unrestricted
            assert not any(row.get('reasoning_efforts') for row in rows)
            assert fx.trace == [('GET', DISCOVERY), ('GET', fx.model_path)], fx.trace
            assert not attempts
        fx.env['OPENCODE_CATALOG_BASE_URL'] = mirror

        fx.configure(enabled=False)
        fx.failure('disabled local profile')
        fx.configure()
        stale = fx.ids('--stale')
        fx.trace_is(())
        assert BASE in stale and LOCAL_ONLY in stale and not ({REMOTE_ONLY, MIRROR_ONLY, DECOY} & set(stale)), stale

        # Stale visibility and display-only pins cannot grant inference.
        # One local ID is denied by discovery; the other is permitted in both
        # lists but unavailable at the selected mount. Neither can send a POST.
        for model, paths in ((LOCAL_ONLY, (DISCOVERY,)), (PIN, (DISCOVERY, fx.model_path))):
            result = fx.invoke('ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                               '--tools', 'none', '--approval', 'prompt', '-p', f'{NAME}:{model}',
                               'Check the unavailable model boundary.')
            assert fx.trace == [('GET', path) for path in paths], fx.trace
            assert result.returncode != 0 and not result.stdout and result.stderr.strip(), result
        assert not attempts, 'external fallback attempted'


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    run(Path(sys.argv[1]).resolve(strict=True))
    print('PASS: named OpenCode Go listing boundaries and terminal failures (loopback only)')
