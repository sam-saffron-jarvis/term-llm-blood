#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_fallback.py ./term-llm."""

from ask_driver import Ask


ANSWER = 'Latency fell to 12 ms — café fixture.'
REPLY = {
    'id': 'chatcmpl-fallback',
    'object': 'chat.completion',
    'choices': [
        {
            'index': 0,
            'message': {'role': 'assistant', 'content': ANSWER},
            'finish_reason': 'stop',
        },
    ],
}

for tty in (True, False):
    mode = 'terminal' if tty else 'pipe'
    # This provider ignores stream=true and returns one ordinary JSON reply.
    with Ask(tty=tty, framing='json', turns=[REPLY], split=7) as s:
        status = s.finish()
        assert status == 0, (mode, status, s.text, s.stderr)
        assert len(s.requests) == 1, (mode, s.requests)
        assert s.requests[0].get('stream') is True, (mode, s.requests)
        if tty:
            # The stripped transcript includes every draw, so a second final
            # print of the same answer still counts as a duplicate.
            assert s.text.count(ANSWER) == 1, (mode, s.text)
        else:
            assert s.stdout == (ANSWER + '\n\n').encode('utf-8'), (mode, s.stdout)

print('OK: JSON fallback displays the answer once on a terminal and through a pipe')
