#!/usr/bin/env python3
"""Exercise live delegated model listings of coexisting named Grok and Copilot profiles."""

from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture


DISCOVERY = '/_proxy/client/v2/providers'
ALIASES = {'research-desk': 'grok', 'writing-desk': 'copilot'}


class CatalogPeer(Fixture):
    def __init__(self, source, *, tag=''):
        super().__init__()
        self.source, self.tag = source, tag
        self.trace = []
        self.hidden = set()
        self.mounts = {}
        self.catalogs = {}
        self.providers = []
        self.sections = []
        self.ids = {}
        self.excluded = {}
        self.ambiguous = ''

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + token_hex(32)
        self.bearer = self.token + ('.' + self.tag if self.tag else '')
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.pop('TERM_LLM_CONFIG')
        self.env.update(PATH=str(bindir), OPENCODE_CATALOG_BASE_URL=self.provider_url + '/unexpected-public')
        kinds = {**ALIASES, 'grok': 'grok', 'copilot': 'copilot'}
        for name, kind in kinds.items():
            prefix = 'test-' + token_hex(8)
            model = prefix + '-model'
            ignored = prefix + '-ignored-codec'
            limited = prefix + '-limited'
            mount = '/fixture/' + token_hex(8) + '/' + name
            self.mounts[name] = mount
            self.ids[name] = [model, limited] if self.tag else [model]
            self.excluded[name] = ignored
            if kind == 'grok':
                rows = [{'model': ignored, 'api_backend': 'chat_completions'},
                        {'model': model, 'id': prefix + '-other-id', 'api_backend': 'responses'},
                        {'id': limited, 'api_backend': 'responses'}]
            else:
                rows = [{'id': ignored, 'model_picker_enabled': False},
                        {'id': model, 'capabilities': {'type': 'chat'},
                         'supported_endpoints': ['/chat/completions', '/responses']},
                        {'id': limited}]
            # Untagged Grok relies on discovered policy, untagged Copilot on
            # local policy. Tagged runs use no model rules to prove the codec
            # itself filters non-Responses or hidden rows.
            local = None if self.tag or name == 'research-desk' else [model]
            remote = {} if self.tag else {'allowed_models': [model] if local is None else [model, limited]}
            self.catalogs[mount + '/models'] = {'data': rows}
            self.providers.append({'id': name, 'family': 'inference',
                                   'config': {'type': kind, **remote},
                                   'routes': [{'name': name, 'profile': kind, 'local_prefix': mount + '/'}]})
            self.sections.extend([f'  {name}:', f'    type: {kind}', f'    model: {model}',
                                  f'    base_url: {self.provider_url}/unexpected-direct/{name}'])
            if local is not None:
                self.sections.append(f'    allowed_models: {json.dumps(local)}')
        config = ['default_provider: research-desk', 'provider_discovery: config', 'providers:',
                  *self.sections, 'proxy:', f'  url: {self.provider_url}', f'  token: {self.token}',
                  f'  providers: {json.dumps(list(kinds))}', 'skills:', '  enabled: false']
        if self.tag:
            config.insert(-2, f'  tag: {self.tag}')
        self.config.write_text('\n'.join(config) + '\n', encoding='utf-8')
        self.config.chmod(0o600)

    def _handler(self):
        fx = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def send_doc(self, status, doc):
                body = json.dumps(doc).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def route(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'wrong bearer'
                    assert self.command == 'GET', 'expected GET only'
                    if self.path == DISCOVERY:
                        providers = [p for p in fx.providers if p['id'] not in fx.hidden]
                        if fx.ambiguous:
                            target = next(p for p in providers if p['id'] == fx.ambiguous)
                            alternate = dict(target['routes'][0], name='alternate-inference',
                                             profile='grok', local_prefix='/alternate-inference/')
                            providers = [dict(p, routes=p['routes'] + [alternate]) if p is target else p
                                         for p in providers]
                        doc = {'revision': 1, 'providers': providers}
                    else:
                        assert self.path in fx.catalogs, 'request escaped exact catalog mounts'
                        doc = fx.catalogs[self.path]
                    self.send_doc(200, doc)
                except AssertionError as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.send_doc(403, {'error': 'loopback only; no forwarding'})

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Handler

    def models(self, name=None, *, as_json=True):
        self.trace.clear()
        args = [self.binary, 'models']
        if name is not None:
            args.extend(['-p', name])
        if as_json:
            args.append('--json')
        result = subprocess.run(args, cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding='utf-8', timeout=8)
        self.assert_clean()
        assert list(self.binary.parent.iterdir()) == [self.binary]
        assert self.token not in result.stdout + result.stderr, 'caller token leaked'
        return result

    def expect_models(self, name=None, *, as_json=True):
        result = self.models(name, as_json=as_json)
        selected = name or 'research-desk'
        assert result.returncode == 0, (selected, self.trace, result.stderr)
        assert self.trace == [('GET', DISCOVERY), ('GET', self.mounts[selected] + '/models')], self.trace
        if as_json:
            assert [row['id'] for row in json.loads(result.stdout)] == self.ids[selected], result.stdout
        else:
            assert result.stdout.startswith(f'Available models from {selected}:\n'), result.stdout
            assert all(model in result.stdout for model in self.ids[selected]), result.stdout
            assert self.excluded[selected] not in result.stdout and f'    {selected}:\n' in result.stdout, result.stdout

    def expect_no_mount(self, name):
        result = self.models(name)
        assert result.returncode != 0 and not result.stdout, (self.trace, result.stdout, result.stderr)
        assert self.trace == [('GET', DISCOVERY)], (self.trace, result.stderr)


def run(source):
    with CatalogPeer(source) as fx:
        fx.expect_models()  # The default is the exact named Grok profile.
        fx.expect_models('writing-desk')
        fx.expect_models('grok')
        fx.expect_models('copilot')
        fx.hidden.add('research-desk')  # Built-in `grok` is still present.
        fx.expect_no_mount('research-desk')
        fx.hidden.clear()
        fx.ambiguous = 'writing-desk'
        fx.expect_no_mount('writing-desk')
    with CatalogPeer(source, tag='catalog.test_lane') as fx:
        fx.expect_models('research-desk')
        fx.expect_models('writing-desk', as_json=False)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    run(Path(sys.argv[1]).resolve(strict=True))
    print('PASS: exact named and built-in Grok/Copilot live catalogs (loopback only)')
