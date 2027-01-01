#!/usr/bin/env python3
"""Three fresh suggestion requests preserve context across two PTY refinements."""

from selector_driver import ITEMS, Session

DOWN = "\x1b[B"
ROUND_TWO = ": refine-round-two"
ROUND_THREE = ": refine-round-three"


def with_first(command):
    return [dict(ITEMS[0], command=command), *ITEMS[1:]]


with Session(
    args=["--print-only", "--file", "orders.txt"],
    rounds=[ITEMS, with_first(ROUND_TWO), with_first(ROUND_THREE)],
    stdout_pipe=True,
) as s:
    contents = (s.root / "orders.txt").read_text(encoding="utf-8")
    if not contents.endswith("\n"):
        contents += "\n"
    context = f"<<<<< FILE: orders.txt >>>>>\n{contents}<<<<< END FILE >>>>>"

    def refine(text):
        s.expect("something else...")
        s.send(DOWN * len(ITEMS))
        s.expect("What else should I know?")
        s.send(text)
        s.send("\r")

    refine('  use "café"  ')
    s.expect(ROUND_TWO)
    refine("  only (totals)  ")
    s.expect(ROUND_THREE)
    s.expect("something else...")
    s.send("\r")
    assert s.finish() == 0, s.text
    assert s.stdout == (ROUND_THREE + "\n").encode(), s.stdout

    assert len(s.requests) == 3, s.requests
    prompts = [
        "count lines",
        'count lines (use "café")',
        'count lines (use "café") (only (totals))',
    ]
    for request, prompt in zip(s.requests, prompts):
        # Go starts a new completion each time rather than replaying past messages.
        messages = request["messages"]
        assert [message["role"] for message in messages] == ["system", "user"], messages
        assert messages[0] == s.requests[0]["messages"][0], messages
        expected = f"{context}\n\nI want to: {prompt}"
        assert messages[1]["content"] == expected, messages[1]

print("OK")
