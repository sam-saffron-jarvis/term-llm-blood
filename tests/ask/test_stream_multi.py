#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_multi.py ./term-llm."""

import json

from ask_driver import Ask, tool


def calls(event):
    return event['choices'][0]['delta']['tool_calls']


# Introduce both calls in one delta, in reverse order. Then complete the
# arguments with index-only continuations in separate deltas.
first = tool(id='read_beta', arguments='{"path":"be', index=1)
calls(first).extend(calls(tool(id='read_alpha', arguments='{"path":"al', index=0)))
turns = [
    [
        first,
        {'choices': [{'index': 0, 'delta': {'tool_calls': [
            {'index': 1, 'function': {'arguments': 'ta.csv"}'}},
        ]}}]},
        {'choices': [{'index': 0, 'delta': {'tool_calls': [
            {'index': 0, 'function': {'arguments': 'pha.csv"}'}},
        ]}}]},
    ],
    ['Both files were read.'],
]
files = {'alpha.csv': 'alpha,17\nalpha,23', 'beta.csv': 'beta,99'}

with Ask(args=['--tools', 'read_file'], turns=turns, files=files) as s:
    assert s.finish() == 0, (s.text, s.stderr)
    assert len(s.requests) == 2, s.requests
    initial, followup = s.requests
    assert initial['stream'] is True and followup['stream'] is True
    messages = followup['messages']
    assert messages[:-3] == initial['messages'], messages
    assistant, *results = messages[-3:]
    assert assistant['role'] == 'assistant', assistant
    actual_calls = [
        (call['id'], call['type'], call['function']['name'], json.loads(call['function']['arguments']))
        for call in assistant['tool_calls']
    ]
    assert actual_calls == [
        ('read_alpha', 'function', 'read_file', {'path': 'alpha.csv'}),
        ('read_beta', 'function', 'read_file', {'path': 'beta.csv'}),
    ], actual_calls
    actual_results = [(msg['role'], msg['tool_call_id'], msg['content']) for msg in results]
    assert actual_results == [
        ('tool', 'read_alpha', '1: alpha,17\n2: alpha,23'),
        ('tool', 'read_beta', '1: beta,99'),
    ], actual_results
    assert 'Both files were read.' in s.text, s.text

print('OK: two streamed tool calls are reassembled and replayed in index order')
