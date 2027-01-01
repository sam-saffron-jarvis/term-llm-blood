#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_info_bursts.py ./term-llm.

Only loopback fixture responses; --print-only makes an approval regression
observable as stdout without executing any suggestion.
"""
import re

from info_viewer_driver import Info

ALT = re.compile(rb'\x1b\[\?1049([hl])')
DONE = 'q/Esc/Enter to exit'
FIRST = 'Synthetic opening paragraph.'
SECOND = 'Synthetic later paragraph.'


def finish(s):
    s.send('q')
    assert s.finish() == 0, s.text
    assert not s.stdout, ('an input burst approved the selector', s.stdout)
    assert ALT.findall(s.raw) == [b'h', b'l'], ('help screen flicker or leak', s.raw)


# Arrows must not be mistaken for Esc; q and CR inside paste are not keys.
with Info(args=['--print-only'], parts=[FIRST + '\n\n', SECOND], start=.5, gap=.3) as s:
    s.open()
    s.expect('Generating help...')
    s.send(b'\x1b[B\x1b[B\x1b[200~q\r\x1b[201~')
    s.expect(FIRST)
    assert ALT.findall(s.raw) == [b'h'], 'left the alternate screen during loading/streaming'
    s.expect(SECOND)
    s.expect(DONE)
    assert ALT.findall(s.raw) == [b'h'], 'swapped screens when completion arrived'
    s.leave()
    finish(s)

# A raw-mode session spanning both views must not let a queued Enter
# intended for help approve the selector. Double Escape also tests decoder
# lookahead when standalone Esc is repeated.
for key in (b'\r\r', b'q\r', b'\x1b\x1b\r', b'\x1bq', b'\x1b\r', b'q\r\r'):
    with Info(args=['--print-only'], parts=[FIRST]) as s:
        s.open()
        s.expect(FIRST)
        s.expect(DONE)
        s.leave(key)
        finish(s)

print('OK: help owns loading navigation and queued dismissal keys without approving')
