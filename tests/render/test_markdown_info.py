#!/usr/bin/env python3
"""Exercise table reflow in Info: python3 -B tests/render/test_markdown_info.py ./term-llm."""

from info_viewer_driver import ITEMS, Info


TABLE = """| Name | Description | Owner |
| --- | --- | --- |
| Alpha | Review the archived snapshot | Platform |
| Beta | Retry after cleanup | Client |
"""
FOOTER = 'q/Esc/Enter to exit'
MENU = 'something else...'
MARKERS = [f'ran-info-table-{i}' for i in range(len(ITEMS))]
SUGGESTIONS = [dict(item, command=f': > {marker}')
               for item, marker in zip(ITEMS, MARKERS)]


def expect_grid(s):
    for part in ('┌', '│ Name', 'Description', 'Owner',
                 '│ Alpha', 'Review the archived snapshot', 'Platform',
                 '│ Beta', 'Retry after cleanup', 'Client', '└', FOOTER):
        s.expect(part)


with Info(items=SUGGESTIONS, cols=80, rows=24, parts=[TABLE]) as s:
    s.expect(MENU)
    s.send('j')
    s.expect('> ' + SUGGESTIONS[1]['command'])
    s.send('i')
    expect_grid(s)

    # Resize immediately on the footer: a resize during the end of paint must
    # still be noticed by the idle input wait. Repeat without sending any keys.
    for _ in range(5):
        narrow_start = s.offset
        s.resize(20, 24)
        for part in ('Name: Alpha', 'Description:', 'Review the', 'archived snapshot',
                     'Owner: Platform', '─' * 19,
                     'Name: Beta', 'Description:', 'Retry after', 'cleanup',
                     'Owner: Client', FOOTER):
            s.expect(part)
        narrow_frame = s.text[narrow_start:s.offset]
        assert not any(border in narrow_frame for border in '┌│└'), narrow_frame
        assert '| Name |' not in narrow_frame, narrow_frame

        s.resize(80, 24)
        expect_grid(s)

    # Enter dismisses Info; it must not approve the highlighted suggestion.
    s.send(b'\r')
    s.expect('> ' + SUGGESTIONS[0]['command'])
    s.expect(MENU)
    s.send('q')
    assert s.finish() == 0, s.text
    assert len(s.requests) == 2, 'reflow or dismissal requested more help'
    assert s.stdout == b'', s.stdout
    assert not any((s.root / marker).exists() for marker in MARKERS), s.text

print('OK: Info switches between a table grid and narrow records without executing')
