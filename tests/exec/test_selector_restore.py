#!/usr/bin/env python3
"""Check exec PTY cleanup: python3 -B tests/exec/test_selector_restore.py ./term-llm."""

import os
import pty
import re
import termios

from selector_driver import ITEMS, Session


CURSOR = re.compile(rb"\x1b\[\?25([lh])")


def default_termios():
    # Session uses a fresh PTY and sets only its window size before exec.
    # Sampling s.fd right after Session starts would race the child's raw mode.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def assert_restored(s, before, name):
    after = termios.tcgetattr(s.fd)
    assert after == before, (name, "termios not restored", before, after)
    cursor = CURSOR.findall(s.raw)
    assert b"l" in cursor and cursor[-1] == b"h", (name, "cursor not restored", cursor)


for name, key in (("selection", b"\r"), ("quit", b"q")):
    with Session(items=ITEMS, stdout_pipe=True) as s:
        s.expect("something else...")
        before = default_termios()
        active = termios.tcgetattr(s.fd)
        assert active[3] & (termios.ICANON | termios.ECHO) == 0, (name, "menu not in raw mode", active)
        assert CURSOR.findall(s.raw)[-1:] == [b"l"], (name, "menu cursor not hidden")
        s.send(key)
        assert s.finish() == 0, (name, s.text)
        assert_restored(s, before, name)
        expected = [b"5", b"orders.txt"] if name == "selection" else []
        assert s.stdout.split() == expected, (name, s.stdout)

# A syntactically valid provider reply without suggestions is an error, not
# a cancellation or a reason to open the selector. Leave the spinner time to
# enter its interactive state, then check terminal cleanup on this path too.
with Session(items=[], delay=0.3, stdout_pipe=True) as s:
    before = default_termios()
    assert s.finish() > 0, s.text
    assert_restored(s, before, "invalid provider reply")
    assert len(s.requests) == 1, s.requests
    assert "no suggestions" in s.text, s.text
    assert "something else..." not in s.text, s.text
    assert s.stdout == b"", s.stdout

print("OK")
