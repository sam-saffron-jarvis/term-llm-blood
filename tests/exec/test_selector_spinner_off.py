#!/usr/bin/env python3
"""Disable the spinner, not the interactive selector or its cancellation."""

from selector_driver import ITEMS, Session


ENV = {"TERM_LLM_NO_SPINNER": "1"}
SECOND = ITEMS[1]["command"]

with Session(args=["--print-only"], delay=0.8, env=ENV, stdout_pipe=True) as s:
    s.expect("something else...")
    s.send(b"\x1b[B")
    s.expect(f"> {SECOND}")
    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert s.stdout == f"{SECOND}\n".encode(), s.stdout
    assert "Thinking" not in s.text, s.text
    assert len(s.requests) == 1, s.requests

with Session(delay=0.8, env=ENV, stdout_pipe=True) as s:
    s.expect("something else...")
    s.send(b"\x03")
    assert s.finish() == 0, s.text
    assert s.stdout == b"", s.stdout
    assert "Thinking" not in s.text, s.text
    assert len(s.requests) == 1, s.requests
    # If the UI hid the cursor, cancellation must leave it visible again.
    last_hide = s.raw.rfind(b"\x1b[?25l")
    assert last_hide == -1 or s.raw.rfind(b"\x1b[?25h") > last_hide, s.raw

print("OK")
