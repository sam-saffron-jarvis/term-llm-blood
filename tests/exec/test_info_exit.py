#!/usr/bin/env python3
"""Dismiss loading help without approval: python3 -B tests/exec/test_info_exit.py ./term-llm."""

from info_viewer_driver import Info, ITEMS


MARKER = 'unexpected-execution.txt'
ITEMS_WITH_MARKER = [
    dict(item, command=f"printf '%s' {index} > {MARKER}")
    for index, item in enumerate(ITEMS)
]
HELP = 'This help response should never reach the screen.'
DISMISS_KEYS = (
    ('q', b'q'),
    ('Q', b'Q'),
    ('Esc', b'\x1b'),
    ('Ctrl-C', b'\x03'),
    ('Enter', b'\r'),
)


for name, key in DISMISS_KEYS:
    # The default expect timeout is four seconds; a successful dismissal must
    # return to the selector well before the first help packet can arrive.
    with Info(items=ITEMS_WITH_MARKER, parts=[HELP], start=12) as s:
        s.open()
        s.expect('Generating help...')
        s.leave(key=key)
        s.send('q')
        status = s.finish()
        assert status == 0, (name, status, s.text)
        assert HELP not in s.text, (name, 'help arrived before dismissal', s.text)
        assert not (s.root / MARKER).exists(), (name, 'suggestion executed', s.text)
        assert s.stdout == b'', (name, 'unexpected stdout', s.stdout)

print('OK: q/Q/Esc/Ctrl-C/Enter dismiss loading help without executing a suggestion')
