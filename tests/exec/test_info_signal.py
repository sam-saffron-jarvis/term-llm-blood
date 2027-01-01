#!/usr/bin/env python3
"""Interrupt pending exec help: python3 -B tests/exec/test_info_signal.py ./term-llm."""

import os
import pty
import signal
import termios

from info_viewer_driver import Info, ITEMS


def default_termios():
    # The running child's PTY may already be raw; sample an untouched PTY.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


MARKER = 'unexpected-help-execution.txt'
SUGGESTIONS = [
    dict(item, command=f"printf ran-{index} > {MARKER}")
    for index, item in enumerate(ITEMS)
]
FIRST = 'This help response is still pending.'
LAST = 'The delayed explanation has arrived.'

before = default_termios()
for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
    with Info(items=SUGGESTIONS, parts=[FIRST, LAST], gap=15) as s:
        s.open()
        s.expect(FIRST)
        assert len(s.requests) == 2, (sig, s.requests)
        assert LAST not in s.text, (sig, s.text)
        assert termios.tcgetattr(s.fd)[3] & (termios.ICANON | termios.ECHO) == 0, sig

        # Deliver a process signal (not a typed key) with no confirmation input.
        os.kill(s.pid, sig)
        assert s.finish(timeout=2) in (0, 1), (sig, s.text)
        assert LAST not in s.text, (sig, s.text)
        assert termios.tcgetattr(s.fd) == before, (sig, 'termios not restored')
        for active, restored in (
            (b'\x1b[?1049h', b'\x1b[?1049l'),  # alternate screen
            (b'\x1b[?25l', b'\x1b[?25h'),      # hidden cursor
            (b'\x1b[?2004h', b'\x1b[?2004l'),  # bracketed paste
        ):
            assert s.raw.rfind(restored) > s.raw.rfind(active) >= 0, (sig, restored, s.raw)
        assert len(s.requests) == 2, (sig, s.requests)
        assert s.stdout == b'', (sig, s.stdout)
        assert not (s.root / MARKER).exists(), (sig, 'suggestion executed')

print('OK: process signals exit pending help, restore the terminal, and execute nothing')
