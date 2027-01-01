#!/usr/bin/env python3
"""Verify scoped Copilot literal-vs-effort resolution on the actual request wire."""

from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import answer, resp


DISCOVERY = '/_proxy/client/v2/providers'
CHAT = '/chat/completions'
RESPONSES = '/responses'


class CatalogPeer(Fixture):
    def _handler(self):
        fx = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def reply(self, status, data, mime='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def route(self):
                request = (self.command, self.path)
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token]
                    if request == ('GET', DISCOVERY):
                        doc = {'revision': 1, 'providers': [{
                            'id': 'copilot', 'family': 'inference',
                            'config': {'allowed_models': fx.allowed},
                            'routes': [{'name': 'copilot', 'profile': 'copilot',
                                        'local_prefix': fx.mount + '/'}],
                        }]}
                    elif request == ('GET', fx.mount + '/models'):
                        doc = {'data': fx.rows}
                    else:
                        assert request == ('POST', fx.mount + fx.endpoint), 'unexpected inference route'
                        size = int(self.headers['Content-Length'])
                        assert 0 < size < 1024 * 1024
                        body = json.loads(self.rfile.read(size))
                        assert body['model'] == fx.model and body['stream'] is True
                        if fx.endpoint == CHAT:
                            assert body.get('reasoning_effort', '') == fx.effort
                            assert body['max_tokens'] == fx.cap
                            rows = answer(fx.marker)
                        else:
                            assert body['reasoning'].get('effort', '') == fx.effort
                            assert body['max_output_tokens'] == fx.cap
                            rows = resp(fx.marker)
                        events = b''.join(f'data: {json.dumps(row)}\n\n'.encode() for row in rows)
                        self.reply(200, events + b'data: [DONE]\n\n', 'text/event-stream')
                        return
                    self.reply(200, json.dumps(doc).encode())
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.reply(403, b'{"error":"loopback fixture only; no forwarding"}')

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Handler


def run(source, *, literal):
    with CatalogPeer() as fx:
        base = 'scoped-fixture-' + uuid4().hex
        selected = base + '-high'
        fx.mount = '/catalog/' + uuid4().hex + '/copilot'
        fx.trace = []
        fx.marker = 'verified scoped selection ' + uuid4().hex
        fx.allowed = [base, selected]
        fx.rows = [{
            'id': base, 'supported_endpoints': [RESPONSES],
            'capabilities': {'type': 'chat', 'supports': {'reasoning_effort': ['  HIGH  ']},
                             'limits': {'max_output_tokens': 3072}},
            'limits': {'max_output_tokens': 2048},
        }]
        if literal:
            fx.rows.insert(0, {'id': selected, 'policy': {'state': 'disabled'},
                               'supported_endpoints': [RESPONSES]})
            fx.rows.append({'id': selected, 'supported_endpoints': [CHAT], 'max_output_tokens': 1216,
                            'limits': {'max_output_tokens': 4096}})
        fx.model = selected if literal else base
        fx.endpoint = CHAT if literal else RESPONSES
        fx.effort = '' if literal else 'high'
        fx.cap = 1216 if literal else 2048
        fx.config.write_text(f'''\
default_provider: copilot
provider_discovery: config
providers:
  copilot:
    model: {selected}
    allowed_models: {json.dumps(fx.allowed)}
proxy:
  url: {fx.provider_url}
  token: {fx.token}
  providers: [copilot]
skills:
  enabled: false
''', encoding='utf-8')
        fx.env['OPENCODE_CATALOG_BASE_URL'] = fx.provider_url + '/unexpected-public-catalog'
        directory = fx.root / 'bin'
        directory.mkdir(mode=0o700)
        binary = directory / 'term-llm'
        shutil.copy2(source, binary)
        fx.env['PATH'] = str(directory)
        assert not binary.samefile(source)
        result = subprocess.run(
            [binary, 'ask', '--text', '--no-session', '--no-search', '--approval', 'prompt',
             '--max-output-tokens', '9000', '-p', 'copilot:' + selected, 'Fixture catalog selection.'],
            cwd=fx.workspace, env=fx.env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding='utf-8', timeout=10,
        )
        fx.assert_clean()
        assert list(directory.iterdir()) == [binary]
        assert fx.trace == [('GET', DISCOVERY), ('GET', fx.mount + '/models'),
                            ('POST', fx.mount + fx.endpoint)], (fx.trace, result.returncode, result.stderr)
        assert fx.token not in result.stdout + result.stderr
        assert result.returncode == 0 and result.stdout.strip() == fx.marker, (result.stdout, result.stderr)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    run(source, literal=False)
    run(source, literal=True)
    print('PASS: scoped Copilot effort variants, literal precedence, and nested output limits (loopback only)')
