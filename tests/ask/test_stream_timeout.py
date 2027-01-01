#!/usr/bin/env python3
"""Check the streaming deadline: python3 -B tests/ask/test_stream_timeout.py ./term-llm."""

from time import monotonic

from ask_driver import Ask


ARGS = ['--text', '--timeout', '400ms']
FIRST = 'A partial answer. '
LAST = 'The stream completed.'
STALL = 3.0
WAIT_LIMIT = 2.0

# Same flag, prompt and SSE payload as the stalled case, but no long gap.
with Ask(args=ARGS, turns=[[FIRST, LAST]], start=0, gap=0) as s:
    assert s.finish(timeout=WAIT_LIMIT) == 0, (s.text, s.stderr)
    assert s.text.strip() == FIRST + LAST, (s.text, s.stderr)
    assert len(s.requests) == 1, s.requests

# The provider sends one delta immediately, then holds the connection open.
# Measure before context cleanup, which may wait for the fixture thread.
started = monotonic()
with Ask(args=ARGS, turns=[[FIRST, LAST]], start=0, gap=STALL) as s:
    status = s.finish(timeout=WAIT_LIMIT)
    elapsed = monotonic() - started
    assert status > 0, (status, s.text, s.stderr)
    assert 0.30 <= elapsed < WAIT_LIMIT, (elapsed, s.text, s.stderr)
    assert len(s.requests) == 1, s.requests
    assert LAST not in s.text, s.text
    diagnostic = s.stderr.lower()
    assert any(term in diagnostic for term in (b'timeout', b'timed out', b'deadline')), s.stderr

print('OK: --timeout 400ms allows a prompt stream and bounds a stalled stream')
