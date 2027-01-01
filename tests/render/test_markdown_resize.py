#!/usr/bin/env python3
"""Resize a live Ask table: python3 -B tests/render/test_markdown_resize.py ./term-llm."""

from time import monotonic

from ask_driver import Ask
from test_markdown_boundaries import answer_on_screen


PREVIEW = (
    'Sensor readings\n\n'
    '| X | Y | Z | T |\n'
    '|---|---|---|---|\n'
    '| 1 | 2 | 3 | 4 |\n'
)
TAIL = '| 5 | 6 | 7 | 8 |\n\nScan complete.'
RECORD = 'Sensor readings\n\nX: 1\nY: 2\nZ: 3\nT: 4'
GRID = '''Sensor readings

┌───┬───┬───┬───┐
│ X │ Y │ Z │ T │
├───┼───┼───┼───┤
│ 1 │ 2 │ 3 │ 4 │'''
BOTTOM = '└───┴───┴───┴───┘'
FINAL = f'{GRID}\n├───┼───┼───┼───┤\n│ 5 │ 6 │ 7 │ 8 │\n{BOTTOM}\n\nScan complete.'
GAP = 2.0
GRID_COLS = 17  # Four one-cell columns, eight cells of padding, five borders.


def main():
    started = monotonic()
    # Widen rather than shrink: every existing record row stays within the
    # new width, so the screen replay need not emulate terminal resize reflow.
    with Ask(turns=[[PREVIEW, TAIL]], gap=GAP, tty=True, cols=GRID_COLS - 1,
             rows=24, env={'NO_COLOR': '1'}) as s:
        s.expect('T: 4', timeout=GAP)
        assert answer_on_screen(s.stdout) == RECORD, s.stdout

        s.resize(GRID_COLS, 24)
        s.expect(BOTTOM, timeout=GAP)
        assert monotonic() - started < GAP, 'resize did not redraw before the next delta'
        assert answer_on_screen(s.stdout) == f'{GRID}\n{BOTTOM}', s.stdout

        assert s.finish(timeout=2 * GAP + 2) == 0, (s.stdout, s.stderr)
        # Replay cursor moves and erases, not just the bytes emitted: stale
        # records or the old bottom border must not survive the two repaints.
        actual = answer_on_screen(s.stdout)
        assert actual == FINAL, (actual, FINAL, s.stdout)
        assert len(s.requests) == 1 and s.requests[0].get('stream') is True, s.requests


if __name__ == '__main__':
    main()
    print('OK: a live Ask table widens from records to a grid in one provider request')
