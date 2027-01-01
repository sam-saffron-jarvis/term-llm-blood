#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_selector_print.py ./term-llm."""

from selector_driver import Session, ITEMS


# Harmless writes make accidental execution observable even if its stdout
# is suppressed. Include repeated spaces and UTF-8 in the selected command.
first = "printf '%s' first > print-first.txt"
second = "printf '%s'  'café  second' > print-second.txt"
items = [dict(ITEMS[0], command=first), dict(ITEMS[1], command=second), *ITEMS[2:]]

with Session(args=["--print-only"], items=items, stdout_pipe=True) as s:
    s.expect("something else...")  # The selector must still appear on the PTY.
    s.send(b"\x1b[B")  # Select the second item, not the top-ranked default.
    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert s.stdout == second.encode("utf-8") + b"\n", repr(s.stdout)
    for marker in ("print-first.txt", "print-second.txt"):
        assert not (s.root / marker).exists(), f"--print-only executed: {marker}"
