#!/usr/bin/env python3
"""Exercise scoped Bedrock Messages over SSE from a physical CLI-only copy."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import quote
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, text_content
from opencode_fixture import mcall, msg
from test_grok_journey import FixtureHandler, egress_sink

DISCOVERY = '/_proxy/client/v2/providers'
# A synthetic inference-profile ARN gives both colons and a slash to escape.
MODEL = 'arn:aws:bedrock:us-east-1:000000000000:inference-profile/us.anthropic.claude-sonnet-4-6'
SYSTEM = 'Use only the synthetic observation requested in this turn.'


class MessagesJourney(Fixture):
    def __init__(self, source, sink):
        super().__init__()
        self.source, self.sink = source, sink
        self.mount = f'/private/{uuid4().hex}/bedrock/'
        self.invoke = self.mount + 'model/' + quote(MODEL, safe='') + '/invoke-with-response-stream'
        self.call_id = 'toolu_' + uuid4().hex
        self.args = {'path': 'sample.txt', 'start_line': 2, 'end_line': 2}
        self.prompt = f'Read only line two of sample.txt. Fixture {uuid4().hex}.'
        self.outside = 'Unrequested line ' + uuid4().hex
        self.witness = 'Observed line 雪 ' + uuid4().hex
        self.parts = ('Scoped SSE ', 'answered café ', uuid4().hex)
        self.trace, self.bodies = [], []

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + uuid4().hex + uuid4().hex
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.check_cli_only()
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        AWS_EC2_METADATA_DISABLED='true', OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.config.write_text(f'''default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: {json.dumps(MODEL)}
    allowed_models: {json.dumps([MODEL])}
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [bedrock]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / self.args['path']
        self.contents = f'{self.outside}\n{self.witness}\n{self.outside}\n'
        self.note.write_text(self.contents, encoding='utf-8')

    def check_cli_only(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'expected an empty directory except for the CLI'

    def discovery(self):
        return {'revision': 1, 'providers': [{
            'id': 'bedrock', 'family': 'inference', 'config': {'type': 'bedrock', 'allowed_models': [MODEL]},
            'routes': [{'name': 'bedrock', 'profile': 'bedrock', 'local_prefix': self.mount, 'websocket': False}],
        }]}

    def check_body(self, body):
        index = len(self.bodies)
        assert index < 2, 'unexpected third inference request'
        assert body['anthropic_version'] == 'bedrock-2023-05-31'
        assert {'model', 'stream', 'input', 'previous_response_id'}.isdisjoint(body)
        assert body['max_tokens'] == 1800
        assert SYSTEM in json.dumps(body['system'])
        tool, = [spec for spec in body['tools'] if spec['name'] == 'read_file']
        assert tool['input_schema']['properties']['path']['type'] == 'string'
        wire = json.dumps(body, ensure_ascii=False)
        assert self.token not in wire and self.outside not in wire
        assert (self.witness in wire) == bool(index), 'file bytes appeared outside the tool receipt'
        messages = body['messages']
        assert messages[0]['role'] == 'user' and text_content(messages[0]) == self.prompt
        assert len(messages) == (3 if index else 1)
        if index:
            assistant, user = messages[-2:]
            assert assistant['role'] == 'assistant' and user['role'] == 'user'
            calls = [part for part in assistant['content'] if part['type'] == 'tool_use']
            assert len(calls) == 1, 'expected a single prior tool call'
            call = calls[0]
            assert call['type'] == 'tool_use' and call['id'] == self.call_id
            assert call['name'] == 'read_file' and call['input'] == self.args
            receipts = [part for part in user['content'] if part['type'] == 'tool_result']
            assert len(receipts) == 1, 'expected a single tool result'
            receipt = receipts[0]
            assert receipt['type'] == 'tool_result' and receipt['tool_use_id'] == self.call_id
            assert not receipt.get('is_error')
            assert text_content(receipt).rstrip('\n') == '2: ' + self.witness

    def events(self, index):
        if not index:
            rows = mcall('read_file', self.args, self.call_id)
            args = rows[2]['delta']['partial_json']
            mid = args.index('sample') + 3
            rows[2:3] = [{**rows[2], 'delta': {'type': 'input_json_delta', 'partial_json': part}}
                         for part in (args[:mid], args[mid:])]
        else:
            rows = msg('')
            rows[2:3] = [{**rows[2], 'delta': {'type': 'text_delta', 'text': part}}
                         for part in self.parts]
        rows[0]['message'].update(id=f'msg_fixture_{index}', model=MODEL)
        rows[0]['message']['usage']['input_tokens'] = 21 if index else 17
        rows[-2]['usage']['output_tokens'] = 5 if index else 3
        return [(f'event: {row["type"]}\r\ndata: ' + json.dumps(row, ensure_ascii=False) + '\r\n\r\n').encode()
                for row in rows]

    def _handler(self):
        fixture = self

        class Peer(FixtureHandler):
            def route(self):
                step = (self.command, self.path)
                fixture.trace.append(step)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fixture.token], 'wrong scoped bearer'
                    assert not any(k.lower().startswith('x-amz-') or k.lower() in ('cookie', 'x-api-key', 'proxy-authorization')
                                   for k in self.headers), 'unexpected authentication header'
                    if step == ('GET', DISCOVERY):
                        return self.doc(200, fixture.discovery())
                    assert step == ('POST', fixture.invoke), 'expected exact URL-escaped scoped invocation'
                    assert self.headers.get_content_type() == 'application/json'
                    assert self.headers.get('Accept') == 'application/json'
                    assert self.headers.get('Anthropic-Version') == '2023-06-01'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    fixture.check_body(body)
                    chunks = fixture.events(len(fixture.bodies))
                    fixture.bodies.append(body)
                    self.reply(200, 'text/event-stream; charset=utf-8', chunks)
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fixture._record_error(f'{step}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = route

        return Peer

    def ask(self):
        return subprocess.run([
            str(self.binary), 'ask', '--json', '--no-session', '--no-search',
            '--approval', 'prompt', '--system-message', SYSTEM, '--tools', 'read_file',
            '--max-output-tokens', '1800', self.prompt,
        ], cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding='utf-8', timeout=18)


def journey(source):
    with egress_sink() as (sink, blocked), MessagesJourney(source, sink) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            result = fx.ask()
            hits = drain()
        fx.assert_clean()
        assert not blocked, ('unexpected egress or catalog call', blocked)
        assert fx.trace == [('GET', DISCOVERY), ('POST', fx.invoke), ('POST', fx.invoke)], (
            fx.trace, result.returncode, result.stdout, result.stderr)
        assert len(fx.bodies) == 2 and result.returncode == 0, (result.stdout, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        kinds = [row['type'] for row in rows]
        assert 'error' not in kinds and kinds[-2:] == ['stats', 'done'], kinds
        answer = ''.join(row['text'] for row in rows if row['type'] == 'text.delta')
        assert answer == ''.join(fx.parts), answer
        usage = [(row['input_tokens'], row['output_tokens']) for row in rows if row['type'] == 'usage']
        assert usage == [(17, 3), (21, 5)], usage
        stats = rows[-2]
        assert (stats['input_tokens'], stats['output_tokens']) == (38, 8), stats
        # The done event reports the final inference; stats covers the entire run.
        assert (stats['llm_calls'], stats['tool_calls'], rows[-1]['tokens']) == (2, 1, 5), stats
        assert all(value not in result.stdout + result.stderr for value in (fx.token, fx.outside))
        assert hits and all(mask == 0x20 for mask in hits), 'expected only an authorized file open'
        assert fx.note.read_text(encoding='utf-8') == fx.contents
        fx.check_cli_only()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    journey(Path(sys.argv[1]))
    print('PASS: CLI-only scoped Bedrock Messages SSE, escaped ID, usage, and actual read_file follow-up (loopback only)')
