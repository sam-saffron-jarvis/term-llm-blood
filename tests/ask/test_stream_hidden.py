#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_hidden.py ./term-llm."""

import json

from ask_driver import Ask


REASONING = 'HIDDENREASONINGFIXTURE'
REASONING_CONTENT = 'HIDDENCONTENTFIXTURE'
REASONING_DETAIL = 'HIDDENDETAILFIXTURE'
REASONING_PART = 'HIDDENPARTFIXTURE'
VISIBLE = 'Here is the public summary.'
REFUSAL_START = 'I cannot provide '
REFUSAL_END = 'the private report.'
EXPECTED = f'{VISIBLE}\n\n{REFUSAL_START}{REFUSAL_END}'


def event(**fields):
    return {'choices': [{'index': 0, 'delta': fields, 'finish_reason': None}]}


def assert_hidden(s):
    # Check the full transcript, not just the final TTY render: a redraw could
    # erase a leak from the screen without erasing it from captured output.
    for marker in (REASONING, REASONING_CONTENT, REASONING_DETAIL, REASONING_PART):
        assert marker not in s.text, f'{marker} leaked to stdout or the TTY'
        assert marker.encode() not in s.stderr, f'{marker} leaked to stderr'


packets = [
    event(reasoning_content=REASONING_CONTENT, content=None),
    event(content=[
        {'type': 'reasoning', 'text': REASONING_PART},
        {'type': 'text', 'text': f'{VISIBLE}\n\n'},
    ]),
    event(reasoning=REASONING),
    event(reasoning_details=[{'type': 'reasoning.text', 'text': REASONING_DETAIL}]),
    event(refusal=REFUSAL_START),
    # Gateways can mirror the refusal delta into content; do not double it.
    event(content=REFUSAL_END, refusal=REFUSAL_END),
]

with Ask(turns=[packets], tty=True) as s:
    s.expect(VISIBLE)
    assert s.finish() == 0, s.text
    assert f'{REFUSAL_START}{REFUSAL_END}' in s.text, s.text
    assert_hidden(s)

with Ask(args=['--json'], turns=[packets]) as s:
    assert s.finish() == 0, (s.text, s.stderr)
    assert_hidden(s)
    events = [json.loads(line) for line in s.text.splitlines()]
    assert ''.join(e['text'] for e in events if e['type'] == 'text.delta') == EXPECTED, events
    assert events[-1]['type'] == 'done', events

# Ordinary JSON fallback is also reached when a gateway ignores stream=true.
refusal = f'{REFUSAL_START}{REFUSAL_END}'
reply = {'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
    'role': 'assistant', 'content': refusal, 'refusal': refusal,
    'reasoning_content': REASONING_CONTENT,
}}]}
with Ask(args=['--porcelain'], turns=[reply], framing='json') as s:
    assert s.finish() == 0, (s.text, s.stderr)
    assert_hidden(s)
    assert s.text.rstrip('\n') == refusal, s.text

print('OK: ask hides reasoning and displays refusal text once')
