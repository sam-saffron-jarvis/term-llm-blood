#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_info_resize.py ./term-llm."""

import fcntl
import struct
import termios

from info_viewer_driver import ITEMS, Info


first_line = 'Resize hook appears now.'
second_line = 'Narrow layouts wrap this sentence.'
wide_line = f'{first_line} {second_line}'
later = 'Later help packet.'
items = list(ITEMS)
items[1] = dict(items[1], command=': > ran-second')

with Info(items=items, cols=80, rows=24, parts=[wide_line, f'\n\n{later}'], gap=3) as s:
    s.open(index=1)
    s.expect(wide_line)

    # The same partial answer must reflow in both directions without any key
    # input. Check newly emitted text, not the earlier rendering in the PTY log.
    narrow_start = len(s.text)
    fcntl.ioctl(s.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 12, 28, 0, 0))
    s.expect(first_line)
    s.expect('Narrow layouts wrap this')
    s.expect('sentence.')
    assert wide_line not in s.text[narrow_start:], 'help did not wrap at the new width'

    fcntl.ioctl(s.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
    s.expect(wide_line)
    assert later not in s.text, 'the reply finished before the resize was observed'

    s.send('q')
    # The original Go selector resets its highlight after Info closes.
    s.expect('> ' + items[0]['command'])
    s.expect('something else...')
    s.send('q')
    assert s.finish() == 0, s.text
    assert len(s.requests) == 2, 'resize or dismissal re-queried the provider'
    assert not (s.root / 'ran-second').exists(), 'dismissing help executed the suggestion'

print('OK: live help reflows on resize and returns to the first command')
