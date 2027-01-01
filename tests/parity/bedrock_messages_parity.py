#!/usr/bin/env python3
"""Offline Bedrock Messages differential: bedrock_messages_parity.py ABS_BINARY go|previous|current.

Each mode runs isolated physical CLI copies against identical synthetic v2
routes. Assertions compare an exact URL and the common request semantics, not
client-generated system prompts or client-specific tool documentation.
"""

import argparse
import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from urllib.parse import quote
import zlib

sys.dont_write_bytecode = True
from tagged_parity import (ARGS, DISCOVERY, PROMPT, SDK_ERROR, Journey, content, drive as sdk_gap,
                        egress_sink, go_read, live_rebind, watch_effect)
from bedrock_responses_parity import CASES as RESPONSES_CASES, drive as responses_control
from opencode_fixture import mcall, msg
from test_grok_journey import FixtureHandler


@dataclass(frozen=True)
class Case:
    label: str
    selector: str
    wire: str
    region: str = ''
    binary: bool = False
    tool: bool = False
    sdk_only: bool = False
    budget: int = 500
    cap: int = 500
    mapped: bool = False


SONNET = 'us.anthropic.claude-sonnet-4-6'
HAIKU = 'anthropic.claude-haiku-4-5-20251001-v1:0'
ARN = 'arn:aws:bedrock:us-east-1:000000000000:inference-profile/' + SONNET
CASES = (
    Case('SSE / bed-proof ID', SONNET, SONNET, tool=True),
    Case('AWS EventStream / bed-proof ID', SONNET, SONNET, binary=True, tool=True),
    Case('AWS EventStream / escaped versioned ID', HAIKU, HAIKU, binary=True),
    Case('default region', 'claude-sonnet-4-6', SONNET),
    Case('EU region', 'claude-sonnet-4-6', 'eu.anthropic.claude-sonnet-4-6', region='eu-west-1'),
    Case('AP region', 'claude-sonnet-4-6', 'ap.anthropic.claude-sonnet-4-6', region='ap-southeast-2'),
    Case('escaped ARN', ARN, ARN),
    Case('Bedrock output cap', SONNET, SONNET, budget=200000, cap=64000),
    Case('local alias overrides region', 'claude-sonnet-4-6', HAIKU, region='eu-west-1', mapped=True),
)
# Candidate-only gaps belong in this versioned gate, not a permanent test.
CURRENT_GAPS = (
    Case('Messages thinking suffix', SONNET + '-thinking', SONNET, sdk_only=True),
    Case('unverified friendly alias', 'claude-haiku-4-5', HAIKU, sdk_only=True),
    Case('non-Anthropic Bedrock ID', 'amazon.fixture-v1:0', 'amazon.fixture-v1:0', sdk_only=True),
)
TEXT_PROMPT = 'Reply with the Bedrock transport fixture marker.'
ANSWER = ('Bedrock transport ', 'fixture succeeded.')
MIME_AWS = 'application/vnd.amazon.eventstream'


def aws_frame(row):
    """Independent AWS wire encoder: 12-byte prelude, typed headers, payload, CRC."""
    headers = b''
    for name, value in ((b':message-type', b'event'), (b':event-type', b'chunk'),
                        (b':content-type', b'application/json')):
        headers += bytes([len(name)]) + name + struct.pack('>BH', 7, len(value)) + value
    payload = json.dumps({'bytes': base64.b64encode(json.dumps(row).encode()).decode('ascii')}).encode()
    prelude = struct.pack('>II', 16 + len(headers) + len(payload), len(headers))
    frame = prelude + struct.pack('>I', zlib.crc32(prelude)) + headers + payload
    return frame + struct.pack('>I', zlib.crc32(frame))


class MessagesJourney(Journey):
    def __init__(self, binary, case, sink):
        invoke = 'model/' + quote(case.wire, safe='') + '/invoke-with-response-stream'
        super().__init__(binary, ('bedrock', case.selector, invoke, ''), False, sink)
        self.case = case
        self.allowed = list(dict.fromkeys((case.selector, case.wire)))
        self.parts = ANSWER
        self.prompt = PROMPT if case.tool else TEXT_PROMPT

    def _setup(self, root):
        super()._setup(root)
        self.env.update(AWS_EC2_METADATA_DISABLED='true', AWS_CONFIG_FILE=str(root / 'absent-aws-config'),
                        AWS_SHARED_CREDENTIALS_FILE=str(root / 'absent-aws-credentials'))
        region = f'    region: {self.case.region}\n' if self.case.region else ''
        mapping = f'    model_map: {json.dumps({self.case.selector: self.case.wire})}\n' if self.case.mapped else ''
        self.config.write_text(f'''default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: {json.dumps(self.case.selector)}
    allowed_models: {json.dumps(self.allowed)}
{region}{mapping}  other:
    type: openai_compatible
    model: fallback-forbidden
    base_url: {self.sink}/second-provider
    api_key: synthetic-unused
proxy:
  url: {self.provider_url}
  token: "{self.token}"
  providers: [bedrock]
''', encoding='utf-8')

    def argv(self):
        return [str(self.cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--max-output-tokens', str(self.case.budget),
                *(['--tools', 'read_file'] if self.case.tool else []),
                '-p', 'bedrock:' + self.case.selector, self.prompt]

    def check_post(self, headers, body):
        index = len(self.bodies)
        assert index < (2 if self.case.tool else 1), 'retry or unexpected follow-up'
        assert headers.get_content_type() == 'application/json'
        assert headers.get_all('Accept') == ['application/json']
        assert headers.get_all('Anthropic-Version') == ['2023-06-01']
        assert not any(h in headers for h in ('Anthropic-Beta', 'X-Amz-Date', 'X-Amz-Security-Token',
                                              'X-Api-Key', 'Proxy-Authorization', 'Cookie'))
        assert body['anthropic_version'] == 'bedrock-2023-05-31'
        assert body['max_tokens'] == self.case.cap
        assert not {'model', 'stream', 'input', 'max_output_tokens', 'previous_response_id',
                    'anthropic_beta'} & body.keys()
        history = body['messages']
        assert history[0]['role'] == 'user' and content(history[0]['content']) == self.prompt
        network_text = json.dumps(body)
        assert self.token not in network_text and self.unrequested not in network_text
        assert (self.witness in network_text) == bool(index), 'read value appeared on the wrong request'
        if self.case.tool:
            assert {t['name'] for t in body['tools']} <= {'read_file', 'manage_workspace'}
            assert body['tool_choice'] == {'type': 'auto', 'disable_parallel_tool_use': False}
            [read] = [t for t in body['tools'] if t['name'] == 'read_file']
            assert read['input_schema']['properties']['path']['type'] == 'string'
        else:
            assert not body.get('tools'), 'read tool offered without request'
        if not index:
            assert len(history) == 1, 'unexpected initial history'
            return
        # Go moves an ephemeral cache marker to the newest user block.
        assert len(history) == 3
        assert content(history[0]['content']) == content(self.bodies[0]['messages'][0]['content'])
        call, result = history[-2:]
        assert call['role'] == 'assistant' and result['role'] == 'user'
        [tool] = call['content']
        assert tool == {'type': 'tool_use', 'id': self.call_id, 'name': 'read_file', 'input': ARGS}
        [receipt] = result['content']
        assert receipt['type'] == 'tool_result' and receipt['tool_use_id'] == self.call_id
        assert not receipt.get('is_error') and content(receipt['content']) == '2: ' + self.witness

    def stream(self, index):
        if self.case.tool and not index:
            start, block, args, *tail = mcall('read_file', ARGS, self.call_id)
            raw = args['delta']['partial_json']
            split = raw.index('sample') + 2
            rows = [start, block, *({**args, 'delta': {**args['delta'], 'partial_json': part}}
                                    for part in (raw[:split], raw[split:])), *tail]
        else:
            start, block, delta, *tail = msg('')
            rows = [start, block, *({**delta, 'delta': {**delta['delta'], 'text': part}}
                                    for part in self.parts), *tail]
        if self.case.binary:
            # Split some frames across writes and also place several frames in
            # the same write; a frame is not synonymous with a socket read.
            data = b''.join(aws_frame(row) for row in rows)
            return [data[:5], data[5:19], data[19:97], data[97:]]
        return [(f'event: {row["type"]}\r\ndata: {json.dumps(row)}\r\n\r\n').encode() for row in rows]

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                call = self.command, self.path
                fx.trace.append(call)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'wrong scoped bearer'
                    if call == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                    else:
                        assert call == fx.post, ('unexpected request', call)
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 1024 * 1024
                        body = json.loads(self.rfile.read(size))
                        fx.check_post(self.headers, body)
                        chunks = fx.stream(len(fx.bodies))
                        fx.bodies.append(body)
                        self.reply(200, MIME_AWS + '; fixture=wire' if fx.case.binary else 'text/event-stream', chunks)
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command}: {exc or type(exc).__name__}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = route

        return Peer


def drive(binary, mode, case):
    with egress_sink() as (sink, blocked), MessagesJourney(binary, case, sink) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            if case.tool and mode == 'go':
                shown = go_read(fx)
            else:
                run = subprocess.run(fx.argv(), env=fx.env, cwd=fx.workspace, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=12)
                shown = run.stdout + run.stderr
            hits = drain()
        fx.assert_clean()
        fx.only_cli()
        assert not blocked, 'unexpected public catalog or alternate route'
        assert all(value not in shown for value in (fx.token, fx.witness, fx.unrequested))
        assert fx.note.read_text(encoding='utf-8') == fx.original
        if mode == 'previous' or case.sdk_only:
            assert run.returncode == 1 and not run.stdout, ('wrong baseline exit', run.returncode)
            assert json.loads(run.stderr) == SDK_ERROR, 'wrong baseline failure'
            assert not fx.trace and not fx.bodies and not hits, 'baseline attempted work before fallback'
            print(f'OK {mode} {case.label}: SDK required before discovery, inference or file read')
            return
        posts = 2 if case.tool else 1
        assert fx.trace == [('GET', DISCOVERY)] + [fx.post] * posts, (fx.trace, fx._errors)
        assert len(fx.bodies) == posts
        if not (case.tool and mode == 'go'):
            assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (run.returncode, run.stderr)
        if case.tool:
            assert hits and all(mask == 0x20 for mask in hits), 'missing actual approved read'
        else:
            assert not hits, 'unexpected file read'
        route = fx.post[1].removeprefix(fx.mount)
        print(f'OK {mode} {case.label}: {posts} scoped POST(s) /{route}; '
              'Messages body + streamed text' + (' + paired actual read' if case.tool else ''))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an executable')
    for case in CASES + (CURRENT_GAPS if args.mode == 'current' else ()):
        drive(args.binary, args.mode, case)
    responses_control(args.binary, args.mode, RESPONSES_CASES[0])
    if args.mode == 'current':
        profile = ('bedrock', SONNET, 'model/' + SONNET + '/invoke-with-response-stream', '')
        for gap in ('fast', 'mapped models', 'exact URL', 'direct exception', 'no selections',
                    'file reference', 'ambiguous YAML tag'):
            sdk_gap(args.binary, args.mode, profile, tagged=True, gap=gap)
        live_rebind(args.binary, profile)


if __name__ == '__main__':
    main()
