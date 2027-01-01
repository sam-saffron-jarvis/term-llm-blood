#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_badargs.py ./term-llm.

A spawn_script call without a code argument returns a failed JSON receipt as
its tool result; the failed receipt does not abort the turn, and the model's
follow-up answer arrives normally.
"""

import json

from chat_driver import Chat


CALL_ID = 'c1'
FINAL = 'recovered from bad arguments'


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

    receipt = json.loads(result['content'])
    assert {'status', 'cell_id', 'output', 'error'} <= set(receipt), receipt
    assert receipt['status'] == 'failed', receipt
    assert receipt['cell_id'] == '', receipt
    assert receipt['output'] == '', receipt
    assert receipt['error'] and 'code' in receipt['error'], receipt
    assert receipt.get('output_limited') is False, receipt

    assert s.quit() == 0, s.text

print('OK: spawn_script without code fails with a receipt and the chat continues')
