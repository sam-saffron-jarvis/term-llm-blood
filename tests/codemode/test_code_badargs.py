#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_badargs.py ./term-llm.

The control tool in Go decodes missing code as the empty string; the empty
cell completes normally and the provider continues under the same call ID.
"""

import json

from chat_driver import Chat
from cell_fixture import cell_receipt


CALL_ID = 'c1'
FINAL = 'empty cell observed'


with Chat(
    args=('--tools', 'spawn_script'),
    turns=[
        {'calls': [(CALL_ID, 'spawn_script', {})]},
        [FINAL],
    ],
    gap=0,
) as s:
    s.send('run without code\r')
    s.expect(FINAL)
    assert len(s.requests) == 2, s.requests

    initial, followup = s.requests
    messages = followup['messages']
    assert messages[:-2] == initial['messages'], messages
    assistant, result = messages[-2:]
    assert [assistant['role'], result['role']] == ['assistant', 'tool'], messages

    calls = assistant['tool_calls']
    assert len(calls) == 1, calls
    call = calls[0]
    assert call['id'] == result['tool_call_id'] == CALL_ID, messages
    assert call['type'] == 'function' and call['function']['name'] == 'spawn_script', call
    assert json.loads(call['function']['arguments']) == {}, call

    receipt = cell_receipt(result['content'])
    assert receipt['status'] == 'completed' and receipt['state_committed'], receipt
    assert receipt['cell_id'] and receipt['tool_call_id'] == CALL_ID, receipt
    assert not receipt['output'] and not receipt.get('error'), receipt
    assert not receipt.get('output_limited'), receipt

    assert s.quit() == 0, s.text

print('OK: omitted code executes an empty cell and the chat continues')
