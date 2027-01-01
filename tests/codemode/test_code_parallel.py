#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_parallel.py ./term-llm."""


from chat_driver import Chat
from cell_fixture import cell_receipt


with Chat(args=('--tools', 'spawn_script'), gap=0, turns=[
    {'calls': [
        ('call_alpha', 'spawn_script', {'code': 'return 2+2'}),
        ('call_beta', 'spawn_script', {'code': 'return 6*7'}),
    ]},
    ['parallel done'],
]) as s:
    s.send("run both\r")
    s.expect("parallel done")

    assert len(s.requests) == 2, s.requests
    messages = s.requests[-1]['messages']

    # The model requested both calls in one assistant turn; both results
    # must be appended as contiguous tool messages in the same order with
    # the exact tool_call ids preserved.
    assistant = [m for m in messages if m.get('tool_calls')]
    assert len(assistant) == 1, messages
    calls = assistant[0]['tool_calls']
    assert [c['id'] for c in calls] == ['call_alpha', 'call_beta'], calls
    assert [c['function']['name'] for c in calls] == ['spawn_script', 'spawn_script'], calls

    index = messages.index(assistant[0])
    replies = messages[index + 1:]
    assert [m.get('role') for m in replies] == ['tool', 'tool'], replies
    assert [m.get('tool_call_id') for m in replies] == ['call_alpha', 'call_beta'], replies

    first = cell_receipt(replies[0]['content'])
    second = cell_receipt(replies[1]['content'])
    for receipt in (first, second):
        assert receipt['status'] == 'completed', receipt
        assert not receipt.get("error"), receipt
        assert receipt['cell_id'], receipt
    assert first['cell_id'] != second['cell_id'], (first, second)
    # Each result stays paired with the call that requested it.
    assert first['output'].strip() == '4', first
    assert second['output'].strip() == '42', second

    assert s.quit() == 0, s.text[-900:]
