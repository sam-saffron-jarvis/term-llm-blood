#!/usr/bin/env python3
"""Check incremental help output: python3 -B tests/exec/test_info_progress.py ./term-llm."""

from time import monotonic

from info_viewer_driver import Info


FIRST = 'This explanation starts with a preview.'
FINAL = 'This is the final detail.'
GAP = 3

with Info(parts=[FIRST, '\n\n' + FINAL], start=0.05, gap=GAP, framing='chunked') as s:
    # Start the clock before asking for help. The fixture cannot send FINAL
    # until at least GAP seconds later, even if reading the PTY is delayed.
    opened_at = monotonic()
    s.open()
    s.expect(FIRST, timeout=2)
    assert monotonic() - opened_at < GAP, 'preview was not visible before the next delta'
    assert FINAL not in s.text, s.text

    s.expect(FINAL)
    s.expect('q/Esc/Enter to exit')
    s.leave()
    s.send('q')
    assert s.finish() == 0, s.text

print('OK: help shows the first delta before the next arrives and displays the final detail')
