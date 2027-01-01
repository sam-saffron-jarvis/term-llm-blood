#!/usr/bin/env python3
"""Check SSE framing parity: python3 -B tests/exec/test_info_transport.py ./term-llm."""

from info_viewer_driver import Info


FIRST = 'The same response'
LAST = ' arrives with every HTTP framing.'


def check(framing, split):
    with Info(parts=[FIRST, LAST], gap=.25, framing=framing, split=split) as s:
        s.open()
        # expect advances through the transcript: a client that draws the full
        # line only once cannot satisfy both of these with the same draw.
        s.expect(FIRST)
        s.expect(FIRST + LAST)
        s.expect('q/Esc/Enter to exit')
        s.leave()
        s.send('q')
        assert s.finish() == 0, s.text
        assert len(s.requests) == 2, s.requests


for framing in ('length', 'chunked', 'close'):
    for split in (0, 7):
        try:
            check(framing, split)
        except AssertionError as exc:
            raise AssertionError(f'{framing}, split={split}: {exc}') from exc

print('OK: identical SSE streams over length, chunked, and close framing, with or without fragmentation')
