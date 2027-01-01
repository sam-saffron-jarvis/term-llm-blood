#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_tools.py ./term-llm."""

import json

from chat_driver import Chat
from cell_fixture import cell_receipt


CALL_ID = 'c1'
CODE = 'return 2+2'
FINAL = 'final response'


def function_tools(request):
    return {
        entry['function']['name']: entry['function']
        for entry in request.get('tools', [])
        if entry.get('type') == 'function'
    }


with Chat(
    args=('--tools', 'spawn_script'),
    turns=[
        {'calls': [(CALL_ID, 'spawn_script', {'code': CODE})]},
        [FINAL],
    ],
    gap=0,
) as s:
    s.send("compute two plus two\r")
    s.expect(FINAL)
    assert len(s.requests) == 2, s.requests
    initial, followup = s.requests

    # --tools spawn_script exposes spawn_script on every model request.
    for request in (initial, followup):
        tools = function_tools(request)
        assert 'spawn_script' in tools, request
        schema = tools['spawn_script']['parameters']
        assert schema['type'] == 'object', schema
        code = schema['properties']['code']
        assert code['type'] == 'string', code
        assert 'code' in schema.get('required', []), schema

    # The tool exchange is appended contiguously to the initial conversation.
    messages = followup['messages']
    assert messages[:-2] == initial['messages'], messages
    assistant, result = messages[-2:]
    assert [assistant['role'], result['role']] == ['assistant', 'tool'], messages

    calls = assistant['tool_calls']
    assert len(calls) == 1, calls
    call = calls[0]
    assert call['id'] == result['tool_call_id'] == CALL_ID, messages
    assert call['type'] == 'function' and call['function']['name'] == 'spawn_script', call
    assert json.loads(call['function']['arguments']) == {'code': CODE}, call

    receipt = cell_receipt(result['content'])
    assert {'status', 'cell_id', 'output', 'state_committed'} <= set(receipt), receipt
    assert receipt['status'] == 'completed', receipt
    assert receipt['cell_id'], receipt
    assert receipt['output'] == '4', receipt
    assert not receipt.get("error"), receipt

    assert s.quit() == 0, s.text

print('OK: spawn_script tool split across requests with matching call id and output')
