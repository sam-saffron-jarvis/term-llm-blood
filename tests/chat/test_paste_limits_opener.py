#!/usr/bin/env python3
"""Candidate PTY regression: a delayed CSI paste opener cannot submit a draft."""

import os
from pathlib import Path
import sys

from test_paste_limits_journey import CLOSE, OPEN, REPLIES, chat, set_size


def journey(executable):
    with chat(executable) as tty:
        tty.wait_for(lambda: b"\x1b[?2004h" in tty.raw, "bracketed-paste mode")
        tty.paint(0, "Type a message")
        prefix = b"A37PreservedDraft "
        tail = b"A37PasteTail"
        mark = len(tty.raw)
        tty.send(prefix)
        tty.paint(mark, "A37PreservedDraft")
        tty.send(OPEN[:4])  # ESC [ 2 0, still missing 0 ~
        tty.quiet(.25, 0, "partial opener beyond the Escape timeout")
        tty.send(OPEN[4:5])
        tty.quiet(.1, 0, "partial opener after another fragment")
        mark = len(tty.raw)
        tty.send(OPEN[5:] + b"A37PasteHead\r" + tail + CLOSE)
        tty.quiet(.25, 0, "paste containing CR")
        tty.paint(mark, "A37PreservedDraft A37PasteHead")
        tty.paint(mark, "A37PasteTail")
        tty.turn(0, prefix + b"A37PasteHead\n" + tail, tail)
        mark = len(tty.raw)
        set_size(tty.fd, 76, 22)
        tty.paint(mark, REPLIES[0])

        # Unlike a partial opener, a lone Escape still clears the draft.
        mark = len(tty.raw)
        tty.send(b"A37DiscardThis")
        tty.paint(mark, "A37DiscardThis")
        tty.send(b"\x1b")
        tty.quiet(.25, 1, "lone Escape")
        mark = len(tty.raw)
        tty.send(b"A37FreshDraft")
        tty.paint(mark, "A37FreshDraft")
        tty.turn(1, b"A37FreshDraft", b"A37FreshDraft")
        mark = len(tty.raw)
        set_size(tty.fd, 64, 19)
        tty.paint(mark, REPLIES[1])
        tty.quit()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} /absolute/executable")
    journey(sys.argv[1])
    print("OK: delayed paste opener preserves the draft and never submits on pasted CR")
