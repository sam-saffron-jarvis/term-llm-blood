#!/usr/bin/env python3
"""Exercise help viewport navigation: python3 -B tests/exec/test_info_keys.py ./term-llm."""

from info_viewer_driver import Info


ROWS = 12
VIEW_ROWS = ROWS - 1  # The help footer occupies one terminal row.
LINES = [f'Help viewport line [{i:02}]' for i in range(45)]
# A fence preserves one rendered row per marker, unlike paragraph soft breaks.
ANSWER = '```\n' + '\n'.join(LINES) + '\n```\n'

with Info(parts=[ANSWER], cols=72, rows=ROWS) as s:
    s.open()
    # Go follows the bottom as tokens arrive. Go to the beginning first.
    s.expect(LINES[-1])
    s.expect('q/Esc/Enter to exit')
    s.send('g')
    s.expect(LINES[0])
    s.expect(LINES[VIEW_ROWS - 1])

    s.send(b'\x1b[B')  # Down exposes the next row at the bottom.
    s.expect(LINES[VIEW_ROWS])
    s.send(b'\x1b[A')  # Up exposes the first row again.
    s.expect(LINES[0])
    s.expect(LINES[VIEW_ROWS - 1])

    s.send(b'\x1b[6~')  # Page Down must reveal much more than one row.
    s.expect(LINES[VIEW_ROWS])
    s.expect(LINES[2 * VIEW_ROWS - 2])
    s.send(b'\x1b[5~')  # Page Up returns to the first page.
    s.expect(LINES[0])
    s.expect(LINES[VIEW_ROWS - 1])

    s.send('G')
    s.expect(LINES[-1])
    s.send('g')
    s.expect(LINES[0])
    s.expect(LINES[VIEW_ROWS - 1])

    s.leave(key='q')  # Close help, not the selector.
    s.send('q')
    assert s.finish() == 0, s.text
    assert len(s.requests) == 2, s.requests

print('OK: arrows, pages, and g/G scroll help; q returns to the selector')
