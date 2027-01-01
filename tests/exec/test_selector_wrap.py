#!/usr/bin/env python3
"""Check PTY wrapping and execute the original quoted command."""

from selector_driver import ITEMS, Session

COLS = 36
COMMAND = r'''printf '<%s>\n' 'alpha  beta' "gamma   delta"'''
EXPLANATION = "Print the exact arguments."
items = [dict(command=COMMAND, explanation=EXPLANATION, likelihood=10), *ITEMS[1:]]

with Session(items=items, cols=COLS, stdout_pipe=True) as s:
    s.expect("something else...")

    # Use the transcript before approval: a terminal's implicit soft wrap
    # would not insert a newline here, and the later execution echo is irrelevant.
    _, selected, tail = s.text.rpartition("> printf ")
    assert selected, s.text
    command, explanation, _ = tail.partition("\n  " + EXPLANATION)
    assert explanation, s.text
    lines = (selected + command).splitlines()
    assert len(lines) > 1 and all(len(line) <= COLS for line in lines), lines
    assert all(line.startswith("  ") for line in lines[1:]), lines
    assert " ".join(line[2:].strip() for line in lines) == COMMAND, lines

    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert s.stdout == b"<alpha  beta>\n<gamma   delta>\n", s.stdout

print("OK")
