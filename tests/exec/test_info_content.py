#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_info_content.py ./term-llm."""

import json

from info_viewer_driver import Info


def event(choices, **fields):
    chunk = dict(object='chat.completion.chunk', choices=choices, **fields)
    return f'data: {json.dumps(chunk)}\n\n'.encode()


def delta(finish_reason=None, **fields):
    return event([dict(index=0, delta=fields, finish_reason=finish_reason)])


FIRST = 'Visible explanation starts here.'
LAST = 'Visible explanation ends here.'
REASONING_CONTENT = 'PRIVATECONTENTFIXTURE'
REASONING = 'PRIVATEREASONINGFIXTURE'
REASONING_DETAIL = 'PRIVATEDETAILFIXTURE'
USAGE_TOTAL = 987654321

usage = event([], usage=dict(prompt_tokens=987654320, completion_tokens=1,
                             total_tokens=USAGE_TOTAL))
packets = [
    delta(role='assistant'),
    delta(reasoning_content=REASONING_CONTENT),
    delta(content=FIRST, reasoning=REASONING),
    usage,
    delta(
        content=f'\n\n{LAST}',
        reasoning_details=[dict(type='reasoning.text', text=REASONING_DETAIL)],
    ),
    delta(finish_reason='stop'),
    usage,
    b'data: [DONE]\n\n',
]

with Info(raw=packets) as s:
    s.open()
    s.expect(FIRST)
    s.expect(LAST)
    s.expect('q/Esc/Enter to exit')
    s.leave()
    s.send('q')
    assert s.finish() == 0, s.text

    # Inspect the complete transcript, including transient streaming frames.
    transcript = s.text
    for field, marker in (
        ('role', 'assistant'),
        ('reasoning_content', REASONING_CONTENT),
        ('reasoning', REASONING),
        ('reasoning_details', REASONING_DETAIL),
        ('usage', str(USAGE_TOTAL)),
    ):
        assert marker not in transcript, f'{field} was displayed in help'

print('OK: help streams only visible content, ignoring role, reasoning and usage packets')
