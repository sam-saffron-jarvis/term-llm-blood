#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_context.py ./term-llm."""

from ask_driver import Ask


system = 'Answer in "plain text".\nKeep identifiers such as 茶.'
question = 'Which latency changed, and why?'

# Create the files in a different order from the flags. Only the requested
# lines should appear, ahead of the second attachment, stdin and the question.
with Ask(
    args=['-m', system, '-f', 'z-latency.txt:2-3', '--file=a-notes.txt'],
    files={
        'a-notes.txt': 'Deploy finished at 13:00.\n',
        'z-latency.txt': 'omit header\np50 = 12 ms\np95 = 30 ms — café\nomit footer\n',
    },
    stdin='Rollout batch 茶\nPrevious p95 = 42 ms',
    question=question,
    turns=[['Latency ', 'improved.']],
) as s:
    assert s.finish() == 0, s.stderr
    assert s.stdout == b'Latency improved.\n\n', s.stdout
    assert len(s.requests) == 1, s.requests
    request = s.requests[0]
    assert request.get('stream') is True, request
    expected = [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': (
            '<<<<< FILE: z-latency.txt:2-3 >>>>>\n'
            'p50 = 12 ms\np95 = 30 ms — café\n'
            '<<<<< END FILE >>>>>\n'
            '<<<<< FILE: a-notes.txt >>>>>\n'
            'Deploy finished at 13:00.\n'
            '<<<<< END FILE >>>>>\n'
            '<<<<< STDIN >>>>>\n'
            'Rollout batch 茶\nPrevious p95 = 42 ms\n'
            '<<<<< END STDIN >>>>>\n\n'
            'Which latency changed, and why?'
        )},
    ]
    assert request['messages'] == expected, request['messages']

# A later attachment failure must abort before submitting any partial prompt.
with Ask(args=['-f', 'present.txt', '-f', 'missing.txt'],
         files={'present.txt': 'Local attachment contents.\n'}) as s:
    assert s.finish() != 0, s.stdout
    assert not s.requests, s.requests
    assert not s.stdout, s.stdout

print('OK: streaming ask keeps system, file ranges, attachments, stdin and question in order')
