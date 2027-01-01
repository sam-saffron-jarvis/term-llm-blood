#!/usr/bin/env python3
"""Check TTY suggestion ordering: python3 -B tests/exec/test_selector_rank.py ./term-llm."""

from selector_driver import Session, ITEMS


FIRST, LOW, TIED = (item["command"] for item in ITEMS)
# Low rank arrives first; the two leaders must keep their relative wire order.
UNORDERED = [
    {**ITEMS[1], "likelihood": 2},
    {**ITEMS[0], "likelihood": 10},
    {**ITEMS[2], "likelihood": 10},
]

with Session(args=["--print-only"], items=UNORDERED, stdout_pipe=True) as s:
    s.expect("> " + FIRST)
    s.expect(TIED)
    s.expect(LOW)
    s.expect("something else...")
    s.send(b"\x1b[B")
    s.expect("> " + TIED)
    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert s.stdout == (TIED + "\n").encode(), s.stdout

# Deliberately over-return: --max must truncate the ranked list, not the
# provider's wire list, and must prefer the earlier item when cutting a tie.
with Session(args=["--print-only", "--max", "1"], items=UNORDERED, stdout_pipe=True) as s:
    s.expect("> " + FIRST)
    s.expect("something else...")
    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert LOW not in s.text and TIED not in s.text, s.text
    assert s.stdout == (FIRST + "\n").encode(), s.stdout
