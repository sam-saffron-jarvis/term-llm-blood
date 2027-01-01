#!/usr/bin/env python3
"""Run standalone Bedrock AWS EventStream tool and terminal-error journeys."""

import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from urllib.parse import quote
from uuid import uuid4
import zlib

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from opencode_fixture import mcall, msg
from test_grok_journey import FixtureHandler, egress_sink

DISCOVERY = '/_proxy/client/v2/providers'
MODEL = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'
MEDIA = 'application/vnd.amazon.eventstream'
SYSTEM = 'Use only current synthetic fixture data.'
PRIVATE_DIAGNOSTIC = 'fixture-private stream error detail'


def frame(headers, payload):
    """AWS format: big-endian prelude, typed headers, payload, CRC32 trailer."""
    encoded = bytearray()
    for key, value in headers.items():
        name, data = key.encode('ascii'), value.encode('utf-8')
        encoded += struct.pack('!B', len(name)) + name + struct.pack('!BH', 7, len(data)) + data
    prelude = struct.pack('!II', 16 + len(encoded) + len(payload), len(encoded))
    message = prelude + struct.pack('!I', zlib.crc32(prelude)) + encoded + payload
    return message + struct.pack('!I', zlib.crc32(message))


def chunk(event):
    data = base64.b64encode(json.dumps(event, ensure_ascii=False).encode()).decode('ascii')
    if event['type'] == 'message_start':
        # Go's standard Base64 decoder accepts wrapped CRLF.
        data = data[:32] + '\r\n' + data[32:]
    return frame({':message-type': 'event', ':event-type': 'chunk', ':content-type': 'application/json'},
                 json.dumps({'bytes': data}).encode())


def terminal(last, failure):
    if failure == 'missing':
        return b''
    if failure == 'partial':
        return last[:-2]  # HTTP transfer succeeds; the AWS frame's CRC is truncated.
    if failure == 'bad-crc':
        return last[:-1] + bytes([last[-1] ^ 1])
    if failure == 'bad-prelude-crc':
        # Keep the whole-message checksum valid so it cannot mask this failure.
        corrupt = last[:8] + bytes([last[8] ^ 1]) + last[9:-4]
        return corrupt + struct.pack('!I', zlib.crc32(corrupt))
    if failure == 'bad-header':
        # Unknown type for the leading :message-type, valid prelude + trailer.
        at = 13 + last[12]
        corrupt = last[:at] + b'\x0a' + last[at+1:-4]
        return corrupt + struct.pack('!I', zlib.crc32(corrupt))
    if failure == 'bad-length':
        # Header bytes cannot extend past the declared end of this frame.
        prelude = struct.pack('!II', 16, 1)
        body = prelude + struct.pack('!I', zlib.crc32(prelude))
        return body + struct.pack('!I', zlib.crc32(body))
    if failure == 'bad-base64':
        return frame({':message-type': 'event', ':event-type': 'chunk'}, b'{"bytes":"____"}') + last
    if failure == 'late-error':
        return last + terminal(last, 'exception')
    if failure == 'exception':
        return frame({':message-type': 'exception', ':exception-type': 'modelStreamErrorException',
                      ':content-type': 'application/json'},
                     json.dumps({'message': PRIVATE_DIAGNOSTIC}).encode())
    if failure == 'error':
        return frame({':message-type': 'error', ':error-code': 'InternalFailure',
                      ':error-message': PRIVATE_DIAGNOSTIC}, b'')
    assert failure is None
    return last


class EventJourney(Fixture):
    def __init__(self, binary, sink, failure, fail_followup):
        super().__init__()
        self.source, self.sink = binary, sink
        self.failure, self.fail_followup = failure, fail_followup
        self.mount = f'/synthetic/{uuid4().hex}/bedrock/'
        self.endpoint = self.mount + 'model/' + quote(MODEL, safe='') + '/invoke-with-response-stream'
        self.trace, self.bodies = [], []
        self.prompt = 'Observe line two of the fixture note. ' + uuid4().hex
        self.call_id = 'toolu_' + uuid4().hex
        self.answer = ('Scoped ', 'binary café 雪 ', uuid4().hex)
        self.receipt = 'line two 雪 ' + uuid4().hex
        self.outside = 'outside the requested range ' + uuid4().hex

    def _setup(self, root):
        super()._setup(root)
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.binary = bindir / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.assert_cli_only()
        self.note = self.workspace / 'event-note.txt'
        self.args = {'path': str(self.note), 'start_line': 2, 'end_line': 2}
        self.original = f'{self.outside}\n{self.receipt}\n{self.outside}\n'
        self.note.write_text(self.original, encoding='utf-8')
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        AWS_EC2_METADATA_DISABLED='true', OPENCODE_CATALOG_BASE_URL=self.sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        self.config.write_text(f'''default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: "{MODEL}"
    allowed_models: ["{MODEL}"]
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [bedrock]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def assert_cli_only(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'unexpected SDK sibling'

    def discovery(self):
        return {'revision': 1, 'providers': [{'id': 'bedrock', 'family': 'inference',
                    'config': {'type': 'bedrock', 'allowed_models': [MODEL]}, 'routes': [
                        {'name': 'bedrock', 'profile': 'bedrock', 'local_prefix': self.mount, 'websocket': False}]}]}

    def check_body(self, body, followup):
        assert body['anthropic_version'] == 'bedrock-2023-05-31'
        assert {'model', 'stream'}.isdisjoint(body), 'Bedrock invocation puts these fields in the operation URL'
        assert type(body['max_tokens']) is int and body['max_tokens'] > 0
        assert SYSTEM in json.dumps(body['system'])
        declarations = {tool['name']: tool for tool in body['tools']}
        assert len(body['tools']) == 2 and declarations.keys() == {'manage_workspace', 'read_file'}
        assert declarations['read_file']['input_schema']['properties']['path']['type'] == 'string'
        raw = json.dumps(body, ensure_ascii=False)
        assert self.prompt in raw and self.outside not in raw and self.token not in raw
        assert (self.receipt in raw) == followup, 'file bytes are only allowed in the follow-up'
        if followup:
            history = body['messages']
            # Go moves the ephemeral marker from the initial prompt to the
            # newest user block. Require the rest of the history byte for byte.
            expected = deepcopy(self.bodies[0]['messages'])
            assert expected[-1]['content'][-1].pop('cache_control') == {'type': 'ephemeral'}
            assert history[:-2] == expected, 'original prompt lost on tool follow-up'
            assert history[-1]['content'][-1]['cache_control'] == {'type': 'ephemeral'}
            invoke, reply = history[-2:]
            assert (invoke['role'], reply['role']) == ('assistant', 'user')
            call, = invoke['content']
            result, = reply['content']
            assert call == {'type': 'tool_use', 'id': self.call_id, 'name': 'read_file', 'input': self.args}
            assert result['type'] == 'tool_result' and result['tool_use_id'] == self.call_id
            assert result.get('is_error', False) is False
            text = '2: ' + self.receipt
            assert result['content'] in (text, [{'type': 'text', 'text': text}]), 'wrong file slice'

    def events(self, followup):
        if followup:
            rows = msg(''.join(self.answer))
            rows[0]['message']['usage'].update(input_tokens=21, cache_read_input_tokens=5,
                                              cache_creation_input_tokens=3)
            rows[-2]['usage']['output_tokens'] = 5
            return rows[:2] + [{**rows[2], 'delta': {'type': 'text_delta', 'text': part}}
                               for part in self.answer] + rows[3:]
        rows = mcall('read_file', self.args, self.call_id)
        args = rows[2]['delta']['partial_json']
        at = args.index('event-note') + 3
        return rows[:2] + [{**rows[2], 'delta': {'type': 'input_json_delta', 'partial_json': part}}
                           for part in (args[:at], args[at:])] + rows[3:]

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            protocol_version = 'HTTP/1.1'

            def eventstream(self, frames):
                self.send_response(200)
                self.send_header('Content-Type', MEDIA + '; fixture=loopback')
                self.send_header('Transfer-Encoding', 'chunked')
                self.send_header('Connection', 'close')
                self.end_headers()
                # Split the first real frame across chunk boundaries (including its length,
                # payload, and checksum), then deliver several whole frames in one chunk.
                first, *rest = frames
                for data in (first[:2], first[2:11], first[11:-5], first[-5:-1], first[-1:] + b''.join(rest)):
                    self.wfile.write(f'{len(data):X}\r\n'.encode() + data + b'\r\n')
                    self.wfile.flush()
                self.wfile.write(b'0\r\n\r\n')
                self.close_connection = True

            def route(self):
                request = (self.command, self.path)
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'wrong scoped bearer'
                    assert not any(h.lower().startswith('x-amz-') or h.lower() in ('x-api-key', 'proxy-authorization')
                                   for h in self.headers), 'unexpected auth header'
                    if request == ('GET', DISCOVERY):
                        return self.doc(200, fx.discovery())
                    assert request == ('POST', fx.endpoint), 'expected escaped Messages invocation under the exact mount'
                    assert len(fx.bodies) < (2 if fx.failure is None or fx.fail_followup else 1), 'replayed inference'
                    assert self.headers.get_content_type() == 'application/json'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    followup = bool(fx.bodies)
                    fx.check_body(body, followup)
                    fx.bodies.append(body)
                    frames = [chunk(row) for row in fx.events(followup)]
                    failure = fx.failure if followup == fx.fail_followup else None
                    frames[-1] = terminal(frames[-1], failure)
                    frames.insert(1, frame({':message-type': 'event', ':event-type': 'ignored-fixture-event'}, b''))
                    self.eventstream(frames)
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{request}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = route

        return Peer

    def ask(self):
        return subprocess.run([self.binary, 'ask', '--json', '--no-spinner', '--no-session', '--no-search',
                               '--approval', 'prompt', '--tools', 'read_file', '--system-message', SYSTEM,
                               '-p', 'bedrock:' + MODEL, self.prompt], cwd=self.workspace, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=10)


def journey(binary, failure=None, *, fail_followup=False):
    with egress_sink() as (sink, blocked), EventJourney(binary, sink, failure, fail_followup) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            proc = fx.ask()
            hits = drain()
        fx.assert_clean()
        fx.assert_cli_only()
        assert not blocked, 'unexpected attempt to use a different origin or public catalog'
        read = failure is None or fail_followup
        assert fx.trace == [('GET', DISCOVERY), *[('POST', fx.endpoint)] * (2 if read else 1)], (
            fx.trace, proc.returncode, proc.stderr)
        assert len(fx.bodies) == (2 if read else 1)
        assert all(mask == 0x20 for mask in hits) and bool(hits) == read, 'unexpected file effect'
        assert fx.note.read_text(encoding='utf-8') == fx.original
        shown = proc.stdout + proc.stderr
        assert all(value not in shown for value in (fx.token, fx.receipt, fx.outside, PRIVATE_DIAGNOSTIC))
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        tools = [row for row in rows if row['type'] in ('tool.started', 'tool.completed')]
        errors = [row for row in rows if row['type'] == 'error']
        if read:
            started, completed = tools  # one approved call, no duplicate tool effects even on terminal failure
            assert started['type'] == 'tool.started' and started['args'] == fx.args
            assert completed['type'] == 'tool.completed' and completed['success'] is True
            assert started['call_id'] == completed['call_id'] == fx.call_id
        else:
            assert not tools, 'a pending read ran without a successful terminal frame'
        if failure is None:
            assert proc.returncode == 0 and not errors, (proc.returncode, proc.stderr, errors)
            text = ''.join(row['text'] for row in rows if row['type'] == 'text.delta')
            assert text == ''.join(fx.answer), 'text was lost, duplicated, or reordered'
            usage = [(row['input_tokens'], row['output_tokens'], row['cached_input_tokens'],
                      row['cache_write_tokens']) for row in rows if row['type'] == 'usage']
            assert usage == [(17, 3, 0, 0), (21, 5, 5, 3)], usage
            stats, = [row for row in rows if row['type'] == 'stats']
            assert tuple(stats[key] for key in ('input_tokens', 'output_tokens',
                                                'cached_input_tokens', 'cache_write_tokens')) == (38, 8, 5, 3), stats
        else:
            assert proc.returncode != 0 and len(errors) == 1 and errors[0]['message'], (failure, proc.returncode)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2:
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        sys.exit('pass an absolute path to an executable')
    journey(binary)
    for failure in ('missing', 'partial', 'bad-crc', 'bad-prelude-crc', 'bad-header',
                    'bad-length', 'bad-base64', 'late-error', 'exception', 'error'):
        journey(binary, failure)
    journey(binary, 'partial', fail_followup=True)
    print('PASS: standalone Bedrock binary EventStream, exact read and usage, terminal failures without replay (loopback)')
