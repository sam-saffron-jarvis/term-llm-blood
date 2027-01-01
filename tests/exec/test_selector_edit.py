#!/usr/bin/env python3
"""Exercise the refinement editor: python3 -B tests/exec/test_selector_edit.py ./term-llm."""

from selector_driver import ITEMS, Session


UP = b"\x1b[A"
DOWN = b"\x1b[B"
LEFT = b"\x1b[D"
RIGHT = b"\x1b[C"
ENTER = b"\r"
BACKSPACE = b"\x7f"

with Session() as s:
    s.expect("something else...")
    s.send(DOWN * len(ITEMS))
    s.expect("What else should I know?")

    # Neither an empty string nor whitespace alone is a refinement or approval.
    s.send(ENTER)
    s.send(" ")
    s.send(ENTER)
    s.send(UP)
    s.expect(f"> {ITEMS[-1]['command']}")
    assert len(s.requests) == 1, s.requests

    # Down re-enters the editor, where j/k/q are text rather than shortcuts.
    s.send(DOWN)
    s.send("jkqé")
    s.expect("jkqé")
    s.send(BACKSPACE)
    s.send(LEFT * 2)
    s.send("é")
    s.send(RIGHT)
    s.send("!")
    s.expect("jék!q")
    assert len(s.requests) == 1, s.requests

    s.send(ENTER)
    s.expect("something else...")
    s.send("q")
    assert s.finish() == 0, s.text

    assert len(s.requests) == 2, s.requests
    first, second = (
        [m["content"] for m in request["messages"] if m["role"] == "user"]
        for request in s.requests
    )
    assert first == ["I want to: count lines"], first
    assert second == ["I want to: count lines (jék!q)"], second
