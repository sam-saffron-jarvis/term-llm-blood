#!/usr/bin/env python3
"""Check two info viewer round trips: python3 -B tests/exec/test_info_restore.py ./term-llm."""

import os
import pty
import re
import termios

from info_viewer_driver import Info


ALT_SCREEN = re.compile(rb"\x1b\[\?1049([hl])")
CURSOR = re.compile(rb"\x1b\[\?25([hl])")
MENU = "something else..."
HELP = "Counts the order records."


def default_termios():
    # Use a separate fresh PTY: the child may already be in raw mode by the
    # time the Info fixture returns.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def assert_interactive(s, stage):
    active = termios.tcgetattr(s.fd)
    assert active[3] & (termios.ICANON | termios.ECHO) == 0, (stage, active)
    assert CURSOR.findall(s.raw)[-1:] == [b"l"], (stage, "cursor not hidden")
    return active


before = default_termios()
with Info(parts=[HELP]) as s:
    s.expect(MENU)
    menu_mode = assert_interactive(s, "initial selector")
    assert ALT_SCREEN.findall(s.raw) == [], "selector entered the alternate screen"

    for cycle, (open_key, dismiss_key) in enumerate((("i", "q"), ("I", "\x1b")), 1):
        start = len(s.raw)
        s.send(open_key)
        s.expect(HELP)
        s.expect("q/Esc/Enter to exit")
        assert_interactive(s, f"viewer {cycle}")
        assert ALT_SCREEN.findall(s.raw[start:]) == [b"h"], (cycle, "viewer did not stay on alternate screen")

        s.leave(dismiss_key)
        assert ALT_SCREEN.findall(s.raw[start:]) == [b"h", b"l"], (cycle, "unbalanced alternate screen")
        restored = assert_interactive(s, f"returned selector {cycle}")
        assert restored == menu_mode, (cycle, "selector termios changed", menu_mode, restored)

    s.send("q")
    assert s.finish() == 0, s.text
    after = termios.tcgetattr(s.fd)
    assert after == before, ("termios not restored on exit", before, after)
    assert CURSOR.findall(s.raw)[-1:] == [b"h"], "cursor not restored on exit"
    assert ALT_SCREEN.findall(s.raw) == [b"h", b"l", b"h", b"l"], "unexpected alternate screen transition"
    assert len(s.requests) == 3, s.requests
    assert s.stdout == b"", s.stdout

print("OK: two info cycles restore the selector and final terminal state")
