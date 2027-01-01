#!/usr/bin/env python3
"""Check that scrolling up detaches exec info from the streaming tail."""

from info_viewer_driver import Info


TOP = 'Start of the explanation'
INITIAL_TAIL = 'End of the first part'
LATER = [f'Later paragraph {n:02}' for n in range(20)]
FINAL_TAIL = 'End of the explanation'
parts = [
    '\n\n'.join([TOP, *(f'Opening paragraph {n:02}' for n in range(20)), INITIAL_TAIL]) + '\n\n',
    '\n\n'.join(LATER[:10]) + '\n\n',
    '\n\n'.join([*LATER[10:], FINAL_TAIL]),
]

with Info(parts=parts, gap=1, cols=60) as s:
    s.open()
    s.expect(INITIAL_TAIL)
    s.send('g')
    s.expect(TOP)

    # Let both later deltas arrive and the stream finish without moving ourselves.
    # The transcript can be a partial redraw; look for any late content, not a
    # repeated copy of the pinned viewport.
    s.expect('q/Esc/Enter to exit')
    transcript = s.text
    for line in [*LATER, FINAL_TAIL]:
        assert line not in transcript, f'viewport jumped while scrolled up: {transcript[-1200:]!r}'

    s.send('G')
    s.expect(FINAL_TAIL)
    s.leave()
    s.send('q')
    assert s.finish() == 0, s.text

print('OK: exec info stays scrolled up while later tokens arrive')
