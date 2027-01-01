#!/usr/bin/env python3
"""Reject provider display controls before showing any selectable suggestions."""

from selector_driver import ITEMS, Session


CONTROLS = (
    ("NUL", "\x00"),
    ("tab", "\t"),
    ("line feed", "\n"),
    ("carriage return", "\r"),
    ("escape", "\x1b"),
    ("DEL", "\x7f"),
    ("C1", "\x85"),
    ("zero-width", "\u200b"),
    ("line separator", "\u2028"),
    ("bidi override", "\u202e"),
)


def assert_rejected(field, name, control):
    # Keep higher-ranked entries valid to catch a partially painted menu.
    items = [dict(item) for item in ITEMS]
    items[-1][field] = f": # ui-control-start{control}#ui-control-end"
    case = f"{field}/{name}"
    try:
        with Session(args=["--print-only"], items=items, stdout_pipe=True) as s:
            # No input, including cancellation: rejection must exit on its own.
            code = s.finish()
            text = s.text
    except AssertionError:
        # Session timeout diagnostics can contain the untrusted transcript.
        raise AssertionError(f"{case}: selector did not reject autonomously") from None

    assert len(s.requests) == 1, f"{case}: did not receive one fixture request"
    assert code > 0, f"{case}: expected a normal nonzero exit, got {code}"
    assert not s.stdout, f"{case}: unexpected stdout"
    for marker in (b"ui-control-start", b"ui-control-end"):
        assert marker not in s.raw, f"{case}: untrusted suggestion text reached the PTY"
    assert any(message in text for message in (
        "invalid command, explanation, or likelihood in suggestion",
        "unsafe text in command suggestion",
    )), f"{case}: missing safe rejection diagnostic"
    assert "something else..." not in text, f"{case}: interactive selection appeared"
    assert "Select a command by number" not in text, f"{case}: numbered selector appeared"
    for item in items[:-1]:
        assert item["command"] not in text, f"{case}: partially displayed suggestions"


for field in ("command", "explanation"):
    for name, control in CONTROLS:
        assert_rejected(field, name, control)

print("OK")
