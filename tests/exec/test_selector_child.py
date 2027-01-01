#!/usr/bin/env python3
"""Check selected-child stdio and exit status: python3 -B tests/exec/test_selector_child.py ./term-llm."""

from selector_driver import ITEMS, Session


command = (
    "printf 'child-%s> ' ready >&2; "
    "IFS= read -r line || exit 6; "
    "printf 'received: %s\\n' \"$line\"; "
    "printf 'child stderr: %s\\n' \"$line\" >&2; "
    "exit 7"
)
items = [dict(ITEMS[0], command=command, explanation="Read and report one input line."), *ITEMS[1:]]
reply = "line from the terminal"

with Session(items=items, stdout_pipe=True) as s:
    s.expect("something else...")
    # The prompt is assembled at runtime, so the menu and echoed command
    # cannot satisfy this check or trigger input before the child starts.
    assert "child-ready> " not in s.text, s.text
    s.send(b"\r")
    s.expect("child-ready> ")
    s.send(reply + "\n")
    s.expect(f"child stderr: {reply}\n")
    status = s.finish()
    assert status == 7, (status, s.text)
    assert s.stdout == f"received: {reply}\n".encode(), s.stdout

print("OK")
