#!/usr/bin/env python3
"""Exercise the pending-request UI: python3 -B tests/exec/test_selector_spinner.py ./term-llm."""

from selector_driver import ITEMS, Session

MARKER = "spinner-executed.txt"
MENU = "something else..."
SUGGESTIONS = [
    dict(item, command=f"echo {index} > {MARKER}")
    for index, item in enumerate(ITEMS, 1)
]

with Session(items=SUGGESTIONS, delay=2) as s:
    s.expect("Thinking")
    s.expect("esc to cancel")
    # Require visible progress, not just a static label drawn before the request.
    s.expect("Thinking 1s")
    assert MENU not in s.text, s.text
    s.expect(MENU)
    assert not (s.root / MARKER).exists(), "command ran before approval"
    s.send(b"\x1b")
    assert s.finish() == 0, s.text
    assert len(s.requests) == 1, s.requests
    assert not (s.root / MARKER).exists(), "command ran when leaving the selector"

for name, key in (("Esc", b"\x1b"), ("Ctrl-C", b"\x03")):
    with Session(items=SUGGESTIONS, delay=8) as s:
        s.expect("Thinking")
        s.expect("esc to cancel")
        s.expect("Thinking 1s")
        s.send(key)
        # Exit well before the fixture could return any suggestions.
        assert s.finish(timeout=3) == 0, (name, s.text)
        assert len(s.requests) == 1, (name, s.requests)
        assert MENU not in s.text, (name, s.text)
        assert not (s.root / MARKER).exists(), f"command ran after {name}"
