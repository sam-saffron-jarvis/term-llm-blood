#!/usr/bin/env python3
"""Check TTY Ctrl-C: python3 -B tests/ask/test_stream_control.py ./term-llm."""

import os
import pty
import re
import signal
import termios
from time import monotonic, sleep

from ask_driver import Ask


FIRST = 'The partial answer is visible.'
LATE = 'The delayed answer has arrived.'
STALL = 8.0
EXIT_LIMIT = 2.0
PRIVATE_MODE = re.compile(rb'\x1b\[\?([0-9;]+)([hl])')


def default_termios():
    # A fresh PTY avoids racing any changes the child makes on startup.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def wait_for_request(s):
    deadline = monotonic() + 4.0
    while not s.requests and monotonic() < deadline:
        sleep(0.01)
    assert len(s.requests) == 1, (s.requests, s.text)


def assert_terminal_restored(s, before, stage):
    after = termios.tcgetattr(s.fd)
    assert after == before, (stage, 'termios not restored', before, after)

    # Inline output may never change these modes. If it does, check their
    # final state instead of requiring a particular sequence of paint codes.
    modes = {b'25': b'h', b'47': b'l', b'1047': b'l', b'1049': b'l', b'2004': b'l'}
    final = modes.copy()
    for params, action in PRIVATE_MODE.findall(s.stdout):
        for mode in params.split(b';'):
            if mode in final:
                final[mode] = action
    assert final == modes, (stage, 'terminal display mode left active', final, s.stdout)
    # If ask never painted anything, the line discipline may have echoed
    # only ^C before the shell gets control back. Answer text is different:
    # it must end on its own line, even when interrupted.
    text = s.text
    assert text in ('', '^C') or text.endswith('\n'), (stage, 'shell prompt would share a line', text)


before = default_termios()
for stage, start in (('pending', STALL), ('streaming', 0)):
    with Ask(turns=[[FIRST, LATE]], start=start, gap=STALL, tty=True) as s:
        wait_for_request(s)
        if stage == 'streaming':
            s.expect(FIRST)
        else:
            assert FIRST not in s.text, (stage, s.text)
        assert LATE not in s.text, (stage, s.text)

        # One typed key only; no Enter, external kill, or PTY hangup.
        s.send(b'\x03')
        status = s.finish(timeout=EXIT_LIMIT)
        assert status in (0, 1, 130, -signal.SIGINT), (stage, status, s.text)
        assert len(s.requests) == 1, (stage, s.requests)
        assert LATE not in s.text, (stage, s.text)
        if stage == 'pending':
            assert FIRST not in s.text, (stage, s.text)
        assert_terminal_restored(s, before, stage)

print('OK: TTY Ctrl-C promptly exits pending and streaming ask and leaves a sane terminal')
