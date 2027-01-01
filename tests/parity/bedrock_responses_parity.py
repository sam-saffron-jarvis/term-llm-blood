#!/usr/bin/env python3
"""Offline Bedrock Responses differential: ABS_BINARY go|previous|current.

Exercise the same YAML and CLI flags on each physical executable copy. Only Go
needs interactive one-session workspace consent for the read case. The fixture
is not an AWS service and does not accept or implement AWS authentication.
"""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from tagged_parity import (ARGS, DISCOVERY, PROMPT, SDK_ERROR, Journey, answer_events,
                        content, drive as sdk_gap, egress_sink, go_read, live_rebind,
                        read_events, watch_effect)


MODEL = 'global.openai.gpt-6-luna'
CHECK = 'check'


@dataclass(frozen=True)
class Case:
    label: str
    selector: str
    configured: str = MODEL
    effort: str = ''
    tool: bool = False
    model_map: tuple = ()
    sdk_only: bool = False
    wire: str = MODEL


CASES = (
    Case('bed-proof resp', MODEL),
    Case('configured effort', '', MODEL + '-low', 'low'),
    Case('explicit bare model replaces configured suffix', MODEL, MODEL + '-high'),
    Case('unprefixed versioned ID', 'openai.gpt-oss-120b-1:0', wire='openai.gpt-oss-120b-1:0'),
    Case('base alias plus effort', 'lab-minimal', effort='minimal', model_map=(('lab', MODEL),)),
    Case('selector effort + read', MODEL + '-high', effort='high', tool=True),
    Case('exact alias before suffix', 'lab-high',
         model_map=(('lab', 'openai.other-fixture'), ('lab-high', MODEL))),
)
# Historical limitations belong here, rather than in an evergreen route test.
CURRENT_GAPS = (
    Case('mapped non-OpenAI protocol', 'synthetic', model_map=(('synthetic', 'amazon.fixture-v1:0'),), sdk_only=True),
    Case('non-OpenAI protocol', 'amazon.fixture-v1:0', 'amazon.fixture-v1:0', sdk_only=True),
)


class BedrockJourney(Journey):
    def __init__(self, binary, case, sink):
        super().__init__(binary, ('bedrock', case.wire, 'openai/v1/responses', ''), False, sink)
        self.case = case
        self.parts = ('fixture-', 'ok') if case.label == 'bed-proof resp' else ('Current scoped ', case.label + ' verified.')
        self.allowed = list(dict.fromkeys(x for x in (case.selector, case.configured, self.model) if x))

    def _setup(self, root):
        super()._setup(root)
        self.env.update(AWS_EC2_METADATA_DISABLED='true', AWS_CONFIG_FILE=str(root / 'absent-aws-config'),
                        AWS_SHARED_CREDENTIALS_FILE=str(root / 'absent-aws-credentials'))
        model_map = ''
        if self.case.model_map:
            model_map = '    model_map: ' + json.dumps(dict(self.case.model_map)) + '\n'
        self.config.write_text(f'''default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: {json.dumps(self.case.configured)}
    allowed_models: {json.dumps(self.allowed)}
{model_map}proxy:
  url: {self.provider_url}
  token: "{self.token}"
  providers: [bedrock]
''', encoding='utf-8')

    def argv(self):
        provider = 'bedrock:' + self.case.selector if self.case.selector else 'bedrock'
        return [str(self.cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--max-output-tokens', '500',
                *(['--tools', 'read_file'] if self.case.tool else []),
                '-p', provider, PROMPT if self.case.tool else CHECK]

    def check_post(self, headers, body):
        index = len(self.bodies)
        assert not self.case.sdk_only and index < (2 if self.case.tool else 1), 'unexpected infer POST'
        assert headers.get_content_type() == 'application/json'
        assert headers.get_all('Accept') == ['text/event-stream']
        assert 'Session_id' not in headers, 'Bedrock does not use the Responses session header'
        assert not any(h in headers for h in ('X-Amz-Date', 'X-Amz-Security-Token', 'Anthropic-Version'))
        assert body['model'] == self.model and body['stream'] is True, 'wrong full model ID or stream flag'
        assert body['store'] is False and body['include'] == ['reasoning.encrypted_content']
        expected_reasoning = {'summary': 'auto'}
        if self.case.effort:
            expected_reasoning['effort'] = self.case.effort
        assert body['reasoning'] == expected_reasoning, ('incorrect reasoning', body['reasoning'])
        assert body['max_output_tokens'] == 500
        assert not {'anthropic_version', 'previous_response_id', 'messages', 'max_tokens'} & body.keys()
        # No session is persisted, but both requests of a turn retain the same cache hint.
        key = body['prompt_cache_key']
        assert isinstance(key, str) and 0 < len(key.encode()) <= 64
        if index:
            assert key == self.bodies[0].get('prompt_cache_key', '')
        network_text = json.dumps(body)
        assert self.token not in network_text and self.unrequested not in network_text
        assert (self.witness in network_text) == bool(index), 'read value appeared on the wrong request'
        history = body['input']
        assert [content(row['content']) for row in history if row.get('role') == 'user'] == [
            PROMPT if self.case.tool else CHECK]
        if not self.case.tool:
            if body.get('tools'):
                assert isinstance(body.get('parallel_tool_calls'), bool)
            else:
                assert 'parallel_tool_calls' not in body
            return
        assert body.get('tool_choice') == 'auto'
        assert isinstance(body.get('parallel_tool_calls'), bool), 'missing explicit tool parallelism'
        # Go can also advertise its workspace-consent management tool.
        assert {t['name'] for t in body['tools']} <= {'read_file', 'manage_workspace'}
        [read] = [t for t in body['tools'] if t['name'] == 'read_file']
        assert read['name'] == 'read_file' and read['type'] == 'function'
        assert read['parameters']['properties']['path']['type'] == 'string'
        if index:
            assert history[:-3] == self.bodies[0]['input'], 'lost existing history'
            reasoning, call, output = history[-3:]
            assert reasoning['type'] == 'reasoning' and reasoning['id'] == 'rs_' + self.call_id
            assert reasoning['encrypted_content'] == 'opaque_' + self.call_id
            assert call['type'] == 'function_call' and call['call_id'] == self.call_id
            assert call['name'] == 'read_file' and json.loads(call['arguments']) == ARGS
            assert output == {'type': 'function_call_output', 'call_id': self.call_id,
                              'output': '2: ' + self.witness}

    def stream(self, index):
        # Go's non-PTY --text output uses the completed item. Keep it as well
        # as the split text deltas, matching real Responses streams.
        rows = read_events(self.call_id) if self.case.tool and index == 0 else answer_events(self.parts)
        return [(f'event: {row["type"]}\r\ndata: {json.dumps(row)}\r\n\r\n').encode()
                for row in rows] + [b'data: [DONE]\r\n\r\n']


def drive(binary, mode, case):
    with egress_sink() as (sink, blocked), BedrockJourney(binary, case, sink) as fx:
        pty_consent = mode == 'go' and case.tool
        with watch_effect(fx.note, opens=True) as drain:
            if pty_consent:
                shown = go_read(fx)
            else:
                run = subprocess.run(fx.argv(), env=fx.env, cwd=fx.workspace, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, encoding='utf-8', timeout=12)
                shown = run.stdout + run.stderr
            hits = drain()
        fx.assert_clean()
        fx.only_cli()
        assert not blocked, 'unexpected external fallback or public metadata request'
        assert not any(secret in shown for secret in (fx.token, fx.witness, fx.unrequested, 'opaque_' + fx.call_id))
        assert fx.note.read_text(encoding='utf-8') == fx.original
        if mode == 'previous' or case.sdk_only:
            assert run.returncode == 1 and not run.stdout, (mode, case.label, run.returncode)
            try:
                error = json.loads(run.stderr)
            except ValueError:
                raise AssertionError('expected structured SDK adapter failure') from None
            assert error == SDK_ERROR, 'unexpected SDK error'
            assert not fx.trace and not fx.bodies and not hits, 'SDK refusal attempted work'
            evidence = 'SDK required before HTTP or file read'
        else:
            expected = [('GET', DISCOVERY)] + [fx.post] * (2 if case.tool else 1)
            assert fx.trace == expected and len(fx.bodies) == len(expected) - 1, fx.trace
            if not pty_consent:
                assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (mode, case.label, run.returncode)
            if case.tool:
                assert hits and all(mask == 0x20 for mask in hits), 'missing real approved read'
            else:
                assert not hits, 'unexpected file read'
            evidence = (f'discovery + {len(fx.bodies)} scoped /openai/v1/responses POST(s); '
                        f'{fx.model} effort={case.effort or "unset"}; SSE text verified')
            if case.tool:
                evidence += '; read and paired receipt verified'
            if pty_consent:
                evidence += ' (one-session PTY consent)'
        print(f'OK {mode} {case.label}: {evidence}')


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
    if args.mode == 'current':
        # Use the established CLI-only SDK and live-switch probes without
        # changing older wave contracts or installing a helper.
        profile = ('bedrock', MODEL, 'openai/v1/responses', '')
        for gap in ('fast', 'mapped models', 'exact URL', 'direct exception', 'no selections',
                    'file reference', 'ambiguous YAML tag'):
            sdk_gap(args.binary, args.mode, profile, tagged=True, gap=gap)
        live_rebind(args.binary, profile)


if __name__ == '__main__':
    main()
