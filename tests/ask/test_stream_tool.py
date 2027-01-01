#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_tool.py ./term-llm."""

import json

from ask_driver import Ask, tool


PATH = 'notes.txt'
QUESTION = 'Read notes.txt and report it.'
CALL_ID = 'call_read_notes'
FINAL = 'Read complete.'


def argument_delta(fragment):
    # OpenAI continuation chunks omit the ID, type, and function name.
    return {
        'object': 'chat.completion.chunk',
        'choices': [{
            'index': 0,
            'delta': {'tool_calls': [{
                'index': 0,
                'function': {'arguments': fragment},
            }]},
            'finish_reason': None,
        }],
    }


def read_notes(contents):
    with Ask(
        args=['--porcelain', '--tools', 'read_file', '--max-turns', '3'],
        question=QUESTION,
        files={PATH: contents},
        turns=[
            [
                tool(id=CALL_ID, name='read_file', arguments='{"pa', index=0),
                argument_delta('th":"no'),
                argument_delta('tes.txt"}'),
            ],
            ['Read ', 'complete.'],
        ],
    ) as s:
        assert s.finish() == 0, (s.stdout, s.stderr, s.requests)
        assert len(s.requests) == 2, s.requests
        initial, followup = s.requests
        assert initial.get('stream') is True and followup.get('stream') is True, s.requests
        assert any(
            entry.get('type') == 'function' and entry['function']['name'] == 'read_file'
            for entry in initial.get('tools', [])
        ), initial

        messages = followup['messages']
        assert messages[:-2] == initial['messages'], messages
        assert messages[-3]['role'] == 'user' and messages[-3]['content'] == QUESTION, messages
        assistant, result = messages[-2:]
        assert [assistant['role'], result['role']] == ['assistant', 'tool'], messages
        calls = assistant['tool_calls']
        assert len(calls) == 1, calls
        call = calls[0]
        assert call['id'] == result['tool_call_id'] == CALL_ID, messages
        assert call['type'] == 'function' and call['function']['name'] == 'read_file', call
        assert json.loads(call['function']['arguments']) == {'path': PATH}, call
        assert s.stdout == f'{FINAL}\n\n'.encode(), (s.stdout, s.stderr)
        return result['content']


# Both runs use identical prompts and responses. Only the contents of the
# sandbox file vary, so the provider's canned answer cannot prove tool success.
# Inspect the actual second request for the newly read, numbered contents.
for contents, expected in (
    ('baseline-111\nlatency-茶', '1: baseline-111\n2: latency-茶'),
    ('changed-999\nlatency-龍', '1: changed-999\n2: latency-龍'),
):
    actual = read_notes(contents)
    assert actual == expected, (actual, expected)
print('OK: fragmented tool arguments produce a streamed follow-up with the current file contents')

# In the absence of an explicit index the array position is relative to each
# SSE event, not to a flattened list of all fragments in the response.
fragments = [tool(id=CALL_ID, arguments='{"pa'), argument_delta('th":"notes.txt"}')]
for packet in fragments:
    del packet['choices'][0]['delta']['tool_calls'][0]['index']
with Ask(args=['--tools', 'read_file'], files={PATH:'unindexed'}, turns=[fragments, [FINAL]]) as s:
    assert s.finish() == 0, (s.stdout, s.stderr)
    assert s.requests[1]['messages'][-1]['content'] == '1: unindexed', s.requests
