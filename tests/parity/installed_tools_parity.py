#!/usr/bin/env python3
"""Installed-profile comparison: installed_tools_parity.py ABS_BINARY go|previous|current.

Each executable loads the same upstream-format installed profile and receives
one identical JSON tool call on a synthetic loopback route. The approval flow
and result envelopes may differ; the script's JSON stdout and external receipt
are checked separately. This compares one ordinary custom tool, not every
profile feature or security boundary.
"""

import argparse
import json
import os
from pathlib import Path

from readers_parity import configure, text, tool
from background_fixture import approve_route, wire_route
from background_parity import one_tool_pair
from installed_tools_fixture import InstalledToolsFixture, DECLARED_VALUE, INHERITED_ENV, PROFILE, SCRIPT, SYSTEM, TOOL
from swarm_fixture import MODEL, RESPONSES_PATH
from chat_session_fixture import Terminal
from profile_tools_fixture import STARTUP_PROMPT

PROMPT = 'Run the installed echo tool on the comparison sample.'
CALL_ID = 'call_parity'
ARGS = {'text': 'Same installed profile sample', 'count': 2}
ANSWER = 'The installed script returned the comparison sample.'
REJECTION = 'Error: Tools are disabled'


def decode_stdout(output, mode):
    # Go presents script stdout as a shell-style result. The native port may
    # replay stdout directly, but never accept a nonzero exit or error envelope.
    if output.startswith('stdout:\n'):
        stdout, sep, status = output.removeprefix('stdout:\n').rpartition('\n\nexit_code: ')
        assert sep and status.strip() == '0', output
        return json.loads(stdout)
    assert mode != 'go', output
    return json.loads(output)


class Scenario:
    def __init__(self, mode):
        self.mode = mode
        self.fixture = None
        self.result = None

    @property
    def receipt(self):
        return self.fixture.journal

    def reply(self, body, index):
        assert 0 <= index < (1 if self.mode == 'previous' else 2), f'unexpected inference request #{index + 1}'
        if self.mode == 'go':
            assert (body['model'], body['stream']) == (MODEL, True), body.get('model')
            assert body.get('reasoning', {}).get('effort') is None, body.get('reasoning')
        else:
            wire_route(body, MODEL)
        users = [text(item['content']) for item in body['input'] if item.get('role') == 'user']
        assert users == [PROMPT], users
        offered = {entry['name']: entry for entry in body.get('tools', []) if entry['type'] == 'function'}
        if self.mode == 'previous':
            assert TOOL not in offered, offered
        else:
            assert {'read_file', TOOL} <= offered.keys(), offered.keys()
            schema = offered[TOOL]['parameters']
            assert schema['type'] == 'object' and schema['additionalProperties'] is False, schema
            assert schema['properties']['text']['type'] == 'string', schema
            count = schema['properties']['count']
            if self.mode == 'go':
                # Go's Responses strict-schema adapter makes optional fields nullable.
                assert set(schema['required']) == {'text', 'count'}, schema
                assert count == {'anyOf': [{'type': 'integer'}, {'type': 'null'}]}, count
            else:
                assert schema['required'] == ['text'] and count == {'type': 'integer'}, schema
        if index == 0:
            assert SYSTEM in json.dumps(body), 'installed system prompt missing'
            assert not self.receipt.exists(), 'script ran before any tool call'
            return tool(TOOL, CALL_ID, ARGS)

        output = one_tool_pair(body, TOOL, CALL_ID, ARGS)
        actual = decode_stdout(output, self.mode)
        assert actual == {
            'args': ARGS,
            'declared': DECLARED_VALUE,
            'inherited': self.fixture.env[INHERITED_ENV] if self.mode == 'go' else None,
        }, actual
        assert self.fixture.invocations() == [ARGS], 'expected one exact script invocation'
        self.result = actual
        return ANSWER


def drive(binary, mode):
    case = Scenario(mode)
    opts = 'sessions: {enabled: false}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    with InstalledToolsFixture(binary, case.reply, config_extra=opts) as fixture:
        case.fixture = fixture
        configure(fixture)  # local Responses/WS fallback and model discovery only
        tty = Terminal(fixture.binary, [fixture.binary, 'chat', '@' + PROFILE], fixture.env,
                       fixture.cwd, rows=44, cols=165)
        try:
            if mode == 'go':
                tty.expect('Allow workspace access?')
                shown = tty.screen()
                assert 'Allow this session' in shown and str(fixture.cwd) in shown, shown
                tty.send(b'2')  # No persistent Go grant.
                tty.read(.2)
            else:
                tty.expect_idle()
                assert STARTUP_PROMPT not in tty.screen(), 'ordinary profile gained a startup prompt'
            assert fixture.posts == 0 and not case.receipt.exists()
            if mode == 'current':
                tty.send(b'/profile on\r')
                tty.expect('Enable installed profile for this chat?')
                tty.expect('y/N (Enter or Esc declines)')
                assert TOOL in tty.screen() and fixture.posts == 0 and not case.receipt.exists()
                tty.send(b'y')
                tty.expect('Installed profile enabled for this chat.')
                tty.expect_idle()
                assert fixture.posts == 0 and not case.receipt.exists()

            tty.send((PROMPT + '\r').encode())
            if mode == 'current':
                approve_route(tty, fixture, TOOL, ARGS, 1,
                              contains=(f'Script: {SCRIPT}', 'SHA-256: ', 'Timeout: 3s'), decision=b'')
                assert not case.receipt.exists(), 'script ran before terminal approval'
                tty.send(b'y')
            tty.expect(REJECTION if mode == 'previous' else ANSWER)
            tty.send(b'/quit\r')
            tty.finish()
            assert fixture.posts == len(fixture.requests) == (1 if mode == 'previous' else 2), fixture.posts
            assert fixture.invocations() == ([] if mode == 'previous' else [ARGS])
            assert all(event['path'] == RESPONSES_PATH and event['body'] is not None
                       for event in fixture.traffic if event['method'] == 'POST')
            assert not fixture._errors, fixture._errors
            assert (case.result is None) == (mode == 'previous')
        except AssertionError as exc:
            raise AssertionError((mode, str(exc), fixture.posts, fixture._errors,
                                  tty.screen()[-1600:])) from exc
        finally:
            tty.close()

    if mode == 'previous':
        print(f'OK previous: {TOOL} not advertised; forced call showed {REJECTION!r} in terminal; '
              'no replay or script receipt (1 POST)')
    else:
        consent = 'exact terminal script approval' if mode == 'current' else 'workspace consent alone'
        print(f'OK {mode}: advertised {TOOL}; matched JSON stdout and one real script receipt '
              f'after {consent} (2 POSTs)')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        cli.error('binary must be an absolute path to an existing executable')
    drive(args.binary.resolve(), args.mode)
