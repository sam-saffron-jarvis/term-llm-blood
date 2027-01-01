#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_resize.py ./term-llm."""

import re
from time import monotonic

from ask_driver import Ask


NARROW_TOP = 'Resize keeps the'
NARROW_BOTTOM = 'answer intact.'
PREVIEW = f'{NARROW_TOP} {NARROW_BOTTOM}'
TAIL = 'The last delta arrived.'
FINAL = f'{PREVIEW} {TAIL}'
GAP = 3.0

started = monotonic()
with Ask(turns=[[PREVIEW, f' {TAIL}']], gap=GAP, tty=True, cols=80, rows=24) as s:
    s.expect(PREVIEW, timeout=GAP)
    narrow_start = len(s.text)
    s.resize(21, 12)
    s.expect(NARROW_TOP, timeout=GAP)
    s.expect(NARROW_BOTTOM, timeout=GAP)
    narrow = s.text[narrow_start:]
    assert re.search(rf'{re.escape(NARROW_TOP)}[ \t]*\n[ \t]*{re.escape(NARROW_BOTTOM)}', narrow), narrow
    assert PREVIEW not in narrow, narrow

    s.resize(80, 24)
    s.expect(PREVIEW, timeout=GAP)
    # Both redraws must happen without help from the next provider packet.
    assert monotonic() - started < GAP, 'resize did not reflow the partial answer midstream'
    assert TAIL not in s.text, s.text

    s.expect(TAIL)
    assert s.finish() == 0, s.text
    # The last delta completes the same paragraph, rather than replacing it.
    assert FINAL in s.text, s.text
    assert len(s.requests) == 1, ('resize re-queried the provider', s.requests)
    assert s.requests[0].get('stream') is True, s.requests

print('OK: ask reflows midstream without losing the final answer or re-querying')
