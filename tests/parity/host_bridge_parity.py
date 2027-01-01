#!/usr/bin/env python3
"""Offline Code Mode host parity: host_bridge_parity.py ABS_BINARY go|previous|current.

The same installed profile, prompt and exact JavaScript cell run on each
executable. A real workspace read feeds an actual custom JSON script. The
loopback peer checks the randomized value and the independent script receipt
before replying. The previous build advertises the underlying tools but rejects the cell.
This compares one host-tool chain, not all Code Mode APIs or approval policy.
"""

import argparse
import json
import os
from pathlib import Path
import secrets

from readers_parity import configure, text, tool
from background_fixture import approve_route, wire_route
from background_parity import one_tool_pair
from installed_tools_parity import decode_stdout
from host_bridge_fixture import (HostBridgeFixture, CODE_TOOLS, DECLARED_VALUE, INHERITED_ENV, MODEL,
                         PROFILE, SCRIPT, SYSTEM, TOOL, enable_code, send)
from swarm_fixture import RESPONSES_PATH
from chat_session_fixture import Terminal
from profile_tools_fixture import STARTUP_PROMPT

PROMPT = 'Run a JavaScript cell to read beacon.txt and pass its value to the installed echo tool.'
PATH = 'beacon.txt'
CALL_ID = 'call_parity'
OUTPUT_MARKER = 'parity:'
ANSWER = 'Verified installed echo from the cell: '
REJECTION = 'Tool is not enabled'
CODE = f'''const names = Object.keys(tools);
if (!names.includes('read_file') || !names.includes('{TOOL}') || names.includes('spawn_script'))
  throw Error('wrong callable roster');
const described = await describeTools(['{TOOL}']);
if (described[0]?.name !== '{TOOL}' || described[0]?.inputSchema?.properties?.text?.type !== 'string')
  throw Error('missing custom tool schema');
const read = await tools['read_file']({{path:'{PATH}'}});
if (read.isError || read.timedOut) throw Error(read.text);
const value = read.text.trim().replace(/^1: /, '');
if (!/^beacon-[0-9a-f]{{20}}$/.test(value)) throw Error('unexpected file result: ' + read.text);
const echoed = await tools['{TOOL}']({{text:value,count:2}});
if (echoed.isError || echoed.timedOut) throw Error(echoed.text);
text('{OUTPUT_MARKER}' + JSON.stringify(echoed.text));'''
ARGS = {'code': CODE, 'label': 'Read and echo fixture beacon', 'max_wait': 15}


def completed_stdout(output, mode):
    if mode == 'go':
        # The Go result presents ordered emissions before a JSON status line.
        if isinstance(output, list):
            assert all(part['type'] in {'text', 'input_text'} for part in output), output
            output = text(output)
        emission, separator, metadata = output.strip().rpartition('\n')
        assert separator, output
        status = json.loads(metadata)
    else:
        # Blood puts text in the native status object.
        status = json.loads(output)
        emission = status['output']
    assert status['status'] == 'completed' and status['cell_id'] and not status.get('error'), status
    assert emission.startswith(OUTPUT_MARKER), emission
    return decode_stdout(json.loads(emission.removeprefix(OUTPUT_MARKER)), mode)


class Scenario:
    def __init__(self, mode):
        self.mode = mode
        self.nonce = 'beacon-' + secrets.token_hex(10)
        self.args = {'text': self.nonce, 'count': 2}
        self.fixture = None
        self.completed = False

    def reply(self, body, index):
        assert index in ((0,) if self.mode == 'previous' else (0, 1)), index
        if self.mode == 'go':
            assert (body['model'], body['stream']) == (MODEL, True), body.get('model')
            assert body.get('reasoning', {}).get('effort') is None, body.get('reasoning')
        else:
            wire_route(body, MODEL)
        users = [text(item['content']) for item in body['input'] if item.get('role') == 'user']
        assert users == [PROMPT], users
        offered = {entry['name'] for entry in body.get('tools', []) if entry['type'] == 'function'}
        assert {'read_file', TOOL} <= offered, offered
        assert offered.intersection(CODE_TOOLS) == (set() if self.mode == 'previous' else set(CODE_TOOLS)), offered
        if index == 0:
            wire = json.dumps(body)
            assert SYSTEM in wire and self.nonce not in wire, 'unexpected initial prompt or evidence leak'
            assert not self.fixture.invocations(), 'script ran before the cell'
            return tool('spawn_script', CALL_ID, ARGS)

        output = one_tool_pair(body, 'spawn_script', CALL_ID, ARGS)
        actual = completed_stdout(output, self.mode)
        inherited = self.fixture.env[INHERITED_ENV] if self.mode == 'go' else None
        assert actual == {'args': self.args, 'declared': DECLARED_VALUE, 'inherited': inherited}, actual
        assert self.fixture.invocations() == [self.args], 'expected one exact script invocation'
        self.completed = True
        return ANSWER + self.nonce


def drive(binary, mode):
    case = Scenario(mode)
    extra = 'sessions: {enabled: false}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    with HostBridgeFixture(binary, case.reply, config_extra=extra) as fixture:
        case.fixture = fixture
        configure(fixture)
        (fixture.cwd / PATH).write_text(case.nonce, encoding='utf-8')
        tty = Terminal(fixture.binary, [fixture.binary, 'chat', '@' + PROFILE], fixture.env,
                       fixture.cwd, rows=44, cols=165)
        try:
            if mode == 'go':
                tty.expect('Allow workspace access?')
                shown = tty.screen()
                assert 'Allow this session' in shown and str(fixture.cwd) in shown, shown
                tty.send(b'2')  # No persistent Go grant.
                tty.read(.2)
            elif mode == 'previous':
                tty.expect_idle()
                assert STARTUP_PROMPT not in tty.screen()
                send(tty, '/profile on')
                tty.expect('Enable installed profile for this chat?')
                tty.expect('y/N (Enter or Esc declines)')
                modal = tty.screen()
                assert TOOL in modal and 'read_file' in modal, modal
                assert all(name not in modal for name in CODE_TOOLS), modal
                tty.send(b'y')
                tty.expect('Installed profile enabled for this chat.')
                tty.expect_idle()
            else:
                enable_code(tty, fixture)
            assert fixture.posts == 0 and not fixture.invocations()

            send(tty, PROMPT)
            if mode == 'current':
                approve_route(tty, fixture, TOOL, case.args, 1,
                              contains=(f'Script: {SCRIPT}', 'SHA-256: ', 'Timeout: 3s'), decision=b'')
                assert not fixture.invocations(), 'script ran before exact terminal approval'
                tty.send(b'y')
            tty.expect(REJECTION if mode == 'previous' else ANSWER + case.nonce, timeout=18)
            send(tty, '/quit')
            tty.finish()
            assert fixture.posts == len(fixture.requests) == (1 if mode == 'previous' else 2), fixture.posts
            assert fixture.invocations() == ([] if mode == 'previous' else [case.args])
            assert all(event['path'] == RESPONSES_PATH and event['body'] is not None
                       for event in fixture.traffic if event['method'] == 'POST')
            assert not fixture._errors, fixture._errors
            assert case.completed == (mode != 'previous')
        except AssertionError as exc:
            raise AssertionError((mode, str(exc), fixture.posts, fixture._errors,
                                  tty.screen()[-1600:])) from exc
        finally:
            tty.close()

    if mode == 'previous':
        print('OK previous: offered read and echo but rejected the exact cell; no replay or script receipt (1 POST)')
    else:
        consent = ('workspace consent' if mode == 'go' else
                   'profile Code Mode consent and separate exact script approval')
        print(f'OK {mode}: same JavaScript discovered the schema, read the fresh beacon, '
              f'and obtained real echo output plus one script receipt after {consent} (2 POSTs)')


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
