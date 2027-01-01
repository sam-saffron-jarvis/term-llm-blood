#!/usr/bin/env python3
"""Real installed-profile chat: workspace read, approved script and delegation."""

import json
import re
from pathlib import Path
import secrets
import sys

from background_fixture import approve_route, calls, has_result, last_user, replay, wire_route
from installed_tools_fixture import (InstalledToolsFixture, DECLARED_ENV, DECLARED_VALUE, DESCRIPTION, INHERITED_ENV,
                         MODEL, SCHEMA, SCRIPT, SYSTEM, TOOL, enable_profile, send)
from teams_fixture import tool_names


DELEGATION = {'spawn_agent', 'wait_agent', 'list_agents', 'continue_agent', 'cancel_agent'}
CHOICE = 'Use the ordinary installed profile tools.'
COMPLETE = 'Verified the ordinary profile tools.'
DELEGATE = 'Ask the fixture developer for a short response.'
ASSIGNMENT = 'Return the fixture-only worker response.'
DELEGATED = 'Verified the delegated worker response.'


def paired_output(body, spec):
    output = replay(body, spec)
    matched = [item for item in body['input'] if item.get('call_id') == spec[0]]
    assert [item['type'] for item in matched] == ['function_call', 'function_call_output'], matched
    return output


def check_profile_wire(body, *, delegate=False):
    wire_route(body, MODEL)
    expected = {'read_file', TOOL} | (DELEGATION if delegate else set())
    assert tool_names(body) == expected, body.get('tools')
    decl, = (item for item in body['tools'] if item['name'] == TOOL)
    assert decl['description'] == DESCRIPTION and decl['parameters'] == SCHEMA, decl
    wire = json.dumps(body)
    assert SYSTEM in wire
    for private in (SCRIPT, DECLARED_ENV, INHERITED_ENV):
        assert private not in wire, private


def ordinary(binary):
    tool_input = {'text': 'precise  text "with quotes" 茶\nnext line ' + secrets.token_hex(5), 'count': 2}
    write_nonce = 'outside-' + secrets.token_hex(10)
    file_nonce = 'workspace-' + secrets.token_hex(10)
    read = ('workspace_read', 'read_file', {'path': 'ordinary.txt', 'start_line': 2, 'end_line': 2})
    bad_type = ('wrong_type', TOOL, {'text': tool_input['text'], 'count': '2'})
    bad_extra = ('extra_field', TOOL, {**tool_input, 'script': 'model-selected.py'})
    approved = ('approved_echo', TOOL, tool_input)
    denied = ('denied_echo', TOOL, tool_input)  # Identical args still require their own approval.

    def peer(body, index):
        check_profile_wire(body)
        users = [item['content'] for item in body['input'] if item.get('role') == 'user']
        assert users == [CHOICE], users
        if index == 0:
            assert file_nonce not in json.dumps(body)
            return calls(read)
        assert paired_output(body, read) == '2: ' + file_nonce
        if index == 1:
            return calls(bad_type)
        out = paired_output(body, bad_type)
        assert 'argument' in out.lower() and 'type' in out.lower(), out
        if index == 2:
            return calls(bad_extra)
        out = paired_output(body, bad_extra)
        assert 'unknown' in out.lower() and 'argument' in out.lower(), out
        if index == 3:
            return calls(approved)
        receipt = json.loads(paired_output(body, approved))
        assert receipt == {'args': tool_input, 'declared': DECLARED_VALUE, 'inherited': None}, receipt
        if index == 4:
            return calls(denied)
        assert index == 5
        assert 'denied by user' in paired_output(body, denied).lower()
        return COMPLETE

    with InstalledToolsFixture(binary, peer) as fx:
        content = f'heading\n{file_nonce}\n'.encode()
        (fx.cwd / 'ordinary.txt').write_bytes(content)
        (fx.root / 'ordinary.txt').write_text(write_nonce + '\n', encoding='utf-8')
        original = (fx.bundle / 'agent.yaml').read_bytes()
        assert b'memory' not in original
        with fx.launch() as tty:
            enable_profile(tty, fx)
            send(tty, CHOICE)
            # The invalid calls must get schema errors without prompting and
            # must not run; the first prompt is for the valid round, only.
            tty.expect(f'Allow {TOOL}?', timeout=7)
            assert fx.posts == 4 and fx.invocations() == []
            scope = approve_route(tty, fx, TOOL, tool_input, 4,
                                  contains=(f'Script: {SCRIPT}', 'SHA-256:', 'Timeout: 3s'), decision=b'')
            assert re.search(r'SHA-256:\s*[0-9a-f]{64}\b', scope), scope
            assert not fx.invocations(), 'script ran before the exact terminal approval'
            tty.send(b'y')
            fx.wait_request(4)
            assert fx.posts == 5 and fx.invocations() == [tool_input]
            approve_route(tty, fx, TOOL, tool_input, 5, contains=(SCRIPT,), decision=b'n')
            tty.expect(COMPLETE, timeout=6)
            tty.expect_idle(timeout=5)
            assert fx.invocations() == [tool_input] and fx.posts == 6
            assert write_nonce not in json.dumps(fx.requests)
            assert (fx.cwd / 'ordinary.txt').read_bytes() == content
            assert (fx.bundle / 'agent.yaml').read_bytes() == original
            send(tty, '/quit')


def delegation(binary):
    proof = 'worker-' + secrets.token_hex(12)
    launch = ('delegate_one', 'spawn_agent', {'agent_name': 'developer', 'prompt': ASSIGNMENT, 'wait': 10})

    def peer(body, index):
        if last_user(body) == ASSIGNMENT:
            assert index == 1 and tool_names(body) == set(), body.get('tools')
            wire_route(body, MODEL)
            assert DELEGATE not in json.dumps(body) and SYSTEM not in json.dumps(body)
            return proof
        check_profile_wire(body, delegate=True)
        assert last_user(body) == DELEGATE
        if index == 0:
            assert proof not in json.dumps(body) and not has_result(body, launch)
            return calls(launch)
        assert index == 2
        receipt = json.loads(paired_output(body, launch))
        assert receipt['status'] == 'completed' and receipt['output'].strip() == proof, receipt
        assert receipt['agent_id'] and receipt['run_id'] and receipt['run_generation'] == 1, receipt
        return DELEGATED

    with InstalledToolsFixture(binary, peer, delegate=True) as fx:
        original = (fx.bundle / 'agent.yaml').read_bytes()
        assert b'memory' not in original and b'spawn_script' not in original
        with fx.launch() as tty:
            enable_profile(tty, fx)
            send(tty, DELEGATE)
            approve_route(tty, fx, 'spawn_agent', launch[2], 1, contains=('pinned parent model', 'Tools: none'))
            tty.expect(DELEGATED, timeout=13)
            tty.expect_idle(timeout=5)
            assert fx.posts == 3 and not fx.invocations()
            assert (fx.bundle / 'agent.yaml').read_bytes() == original
            send(tty, '/quit')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not __debug__:
        raise SystemExit('usage (assertions enabled): test_installed_tools_journey.py /absolute/path/to/term-llm')
    ordinary(sys.argv[1])
    print('OK: unchanged ordinary profile, workspace read, validated exact script approval and one execution')
    delegation(sys.argv[1])
    print('OK: unchanged no-memory profile delegates over its pinned route after exact approval')
