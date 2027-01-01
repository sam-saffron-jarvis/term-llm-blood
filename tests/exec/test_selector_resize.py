#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_selector_resize.py ./term-llm."""

from selector_driver import ITEMS, Session


first, second, third = ITEMS
# The stock awk suggestion also prints "5". Give it distinguishable stdout
# so a correct selection echo cannot mask execution of the wrong command.
items = [first, second, dict(third, command="awk 'END {print NR, FILENAME}' orders.txt")]
with Session(items=items, cols=80, rows=24, stdout_pipe=True) as s:
    s.expect(f"> {first['command']}")
    s.expect(second["explanation"])
    s.expect("something else...")

    s.send(b"\x1b[B")
    s.expect(f"> {second['command']}")
    s.expect("something else...")

    # No keystroke should be needed to reflow the menu. The selection must
    # survive both shrinking and growing the same live terminal.
    s.resize(28, 30)
    s.expect(f"> {second['command']}")
    s.expect("Print only the number of\n  orders.")
    s.expect("something else...")

    s.send(b"\x1b[A")
    s.expect(f"> {first['command']}")
    s.send(b"\x1b[B")
    s.expect(f"> {second['command']}")
    s.expect("something else...")

    s.resize(80, 24)
    s.expect(f"> {second['command']}")
    s.expect(second["explanation"])
    s.expect("something else...")

    s.send(b"\r")
    s.expect(f"$ {second['command']}")
    assert s.finish() == 0, s.text
    assert s.stdout.split() == [b"5"], repr(s.stdout)
    assert len(s.requests) == 1, "resize/navigation must not re-query the provider"

print("OK")
