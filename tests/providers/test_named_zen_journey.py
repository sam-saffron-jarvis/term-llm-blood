#!/usr/bin/env python3
"""Exercise two delegated Zen aliases from a physically copied standalone CLI.

The fixtures supply both the gateway and streaming Chat Completions peer on
numeric loopback; success here does not certify a live gateway or model.
"""

import json
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content
from test_zen_direct_roundtrip import answer, stream
from test_grok_journey import FixtureHandler, egress_sink


DISCOVERY = '/_proxy/client/v2/providers'
DEFAULT, ALTERNATE = 'writing-lab', 'research-lab'
READ = {'path': 'note.txt', 'start_line': 2, 'end_line': 2}


class ZenJourney(Fixture):
    def __init__(self, source, sink, *, tagged):
        super().__init__()
        self.source, self.sink, self.tagged = source, sink, tagged
        nonce = token_hex(8)
        self.selected = ALTERNATE if tagged else DEFAULT
        self.tag = 'lab.read_lane-2' if tagged else ''
        self.profiles = {
            'zen': ('canonical-' + nonce, 'canonical-' + nonce),
            DEFAULT: ('big_pickle', 'big-pickle'),
            ALTERNATE: ('research-' + nonce + '-high', 'research-' + nonce),
        }
        self.mounts = {key: f'/gate/{nonce}/{i}/' for i, key in enumerate(self.profiles)}
        self.selector, self.model = self.profiles[self.selected]
        self.trace, self.bodies = [], []
        self.direct_key = 'fixture-direct-' + token_hex(16)
        intent = 'Read only the second line of ' + READ['path'] if tagged else 'Answer without tools'
        self.prompt = f'{intent}. Request {nonce}.'
        self.answer = f'Scoped Zen stream complete: café 雪 {nonce}'
        self.call_id = 'call_' + nonce
        self.witness = 'Recorded observation 雪 ' + token_hex(16)
        self.outside = 'Outside the requested slice ' + token_hex(16)

    def _setup(self, root):
        super()._setup(root)
        bindir = root / 'cli'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        self.assert_standalone()
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.token = 'sk-tlp-' + token_hex(32)
        self.bearer = 'Bearer ' + self.token + ('.' + self.tag if self.tagged else '')
        entries = ''.join(f'''  {key}:
    type: zen
    model: {configured}
    allowed_models: {json.dumps(self.allowlist(key))}
    base_url: "{self.provider_url}/direct-trap/{key}"
    api_key: "{self.direct_key}"
''' for key, (configured, _) in self.profiles.items())
        tag = f'  tag: {self.tag}\n' if self.tagged else ''
        self.config.write_text(f'''default_provider: {DEFAULT}
provider_discovery: config
providers:
{entries}proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{DEFAULT}, {ALTERNATE}]
{tag}skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / READ['path']
        self.original = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.original, encoding='utf-8')

    def allowlist(self, key):
        return list(dict.fromkeys(self.profiles[key]))

    def assert_standalone(self):
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    @property
    def operation(self):
        return self.mounts[self.selected] + 'chat/completions'

    def discovery(self):
        # The route name, mount and adapter profile aren't the selected provider ID.
        return {'revision': 1, 'providers': [
            {'id': key, 'family': 'inference',
             'config': {'type': 'zen', 'allowed_models': self.allowlist(key)},
             'routes': [{'name': 'zen' if key == 'zen' else key + '-route', 'profile': 'zen',
                         'local_prefix': mount, 'websocket': False}]}
            for key, mount in self.mounts.items()]}

    def validate_body(self, body, index):
        assert body['model'] == self.model and body['stream'] is True, 'wrong wire model or streaming mode'
        if self.tagged:
            assert body.get('reasoning_effort') == 'high', 'effort missing from wire request'
        else:
            assert not body.get('reasoning_effort'), 'plain model inherited another alias effort'
        assert 'input' not in body, 'Responses protocol used for a Chat Completions route'
        messages = body['messages']
        assert [text_content(m) for m in messages if m['role'] == 'user'] == [self.prompt]
        tools = body.get('tools') or []
        if self.tagged:
            assert sorted(t['function']['name'] for t in tools) == ['manage_workspace', 'read_file']
            [tool] = [t for t in tools if t['function']['name'] == 'read_file']
            assert tool['type'] == 'function' and tool['function']['name'] == 'read_file'
            assert tool['function']['parameters']['properties']['path']['type'] == 'string'
        else:
            assert not tools, 'tool-free turn advertised tools'
        raw = json.dumps(body, ensure_ascii=False)
        assert not any(value in raw for value in (self.token, self.direct_key, self.outside))
        if index == 0:
            assert all(m['role'] in ('system', 'user') for m in messages), 'unrequested history or tool receipt'
            assert self.witness not in raw, 'file contents reached peer before the read'
        else:
            assert self.tagged and index == 1, 'unexpected inference request'
            assert messages[:-2] == self.bodies[0]['messages'], 'continuation lost the initial messages'
            assert receipt(messages, self.call_id, 'read_file', READ) == '2: ' + self.witness

    def events(self, index):
        if not self.tagged or index == 1:
            return answer(self.model, self.answer)
        arguments = json.dumps(READ, separators=(',', ':'))
        mid = len(arguments) // 2
        return stream(self.model, [
            {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': self.call_id, 'type': 'function',
                                                 'function': {'name': 'read_file', 'arguments': arguments[:mid]}}]},
            {'tool_calls': [{'index': 0, 'function': {'arguments': arguments[mid:]}}]},
        ], 'tool_calls')

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == [fx.bearer], 'wrong scoped bearer'
                    assert fx.direct_key not in str(self.headers), 'sent local provider credentials'
                    assert not any(key in self.headers for key in ('X-Api-Key', 'Proxy-Authorization', 'Cookie'))
                    if request == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                        return
                    assert request == ('POST', fx.operation), 'unexpected request or wrong alias mount'
                    assert self.headers.get_content_type() == 'application/json'
                    length = int(self.headers['Content-Length'])
                    assert 0 < length <= 1 << 20, 'invalid request length'
                    body = json.loads(self.rfile.read(length))
                    assert isinstance(body, dict), 'request must be an object'
                    index = len(fx.bodies)
                    fx.validate_body(body, index)
                    fx.bodies.append(body)
                    self.reply(200, 'text/event-stream', tuple(fx.events(index)))
                except (AssertionError, KeyError, TypeError, ValueError, OSError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_HEAD = do_CONNECT = do_PUT = do_DELETE = do_PATCH = route

        return Peer

    def ask(self):
        select = ['-p', f'{self.selected}:{self.selector}'] if self.tagged else []
        tools = 'read_file' if self.tagged else 'none'
        return subprocess.run([self.binary, 'ask', '--porcelain', '--no-session', '--no-search', '--skills', 'none',
                               '--approval', 'prompt', '--tools', tools, *select, self.prompt],
                              cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, encoding='utf-8', timeout=10)


def journey(source, *, tagged):
    with egress_sink() as (sink, blocked), ZenJourney(source, sink, tagged=tagged) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            result = fx.ask()
            effects = drain()
        fx.assert_clean()
        assert not blocked, 'attempted external fallback or public catalog access'
        output = result.stdout + result.stderr
        assert not any(value in output for value in (fx.token, fx.direct_key, fx.witness, fx.outside))
        assert result.returncode == 0, (result.returncode, result.stderr, fx.trace)
        assert result.stdout.strip() == fx.answer, 'final streamed answer missing or repeated'
        count = 2 if tagged else 1
        assert fx.trace == [('GET', DISCOVERY), *[('POST', fx.operation)] * count], fx.trace
        assert len(fx.bodies) == count
        if tagged:
            assert effects and all(event == 0x20 for event in effects), 'expected a real open but no file changes'
        else:
            assert not effects, 'tool-free request opened or modified the fixture file'
        assert fx.note.read_text(encoding='utf-8') == fx.original
        fx.assert_standalone()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    journey(source, tagged=False)
    journey(source, tagged=True)
    print('PASS: standalone Zen alias selection, untagged Big Pickle, tagged effort, and real scoped read replay')
