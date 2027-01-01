#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_progress.py ./term-llm."""

from time import monotonic

from ask_driver import Ask


PREVIEW = 'Sydney had the highest p95 at 247 ms.'
FINAL = 'Dublin: 191 ms'
GAP = 3.0

# The clock starts before the process launches, so the second delta cannot
# have been sent before started + GAP. Merely finding both strings in order
# would also pass if ask buffered the complete response before rendering.
started = monotonic()
with Ask(
    turns=[['## Latency report\n\nSydney had the highest p95 at **247 ms**.',
            f'\n\n- {FINAL}']],
    gap=GAP,
    tty=True,
) as s:
    s.expect(PREVIEW, timeout=GAP)
    assert monotonic() - started < GAP, 'TTY preview was not visible before the second delta'
    assert FINAL not in s.text, s.text

    s.expect(f'• {FINAL}')
    assert s.finish() == 0, s.text
    assert '**247 ms**' not in s.text, s.text
    assert f'- {FINAL}' not in s.text, s.text
    assert len(s.requests) == 1 and s.requests[0].get('stream') is True, s.requests

print('OK: ask renders partial Markdown on the TTY before the final delta arrives')
