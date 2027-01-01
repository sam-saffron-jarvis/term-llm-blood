#!/usr/bin/env python3
"""Run with: python3 -B tests/exec/test_info_focus.py ./term-llm."""

from info_viewer_driver import Info, ITEMS


FIRST = "printf '%s'  'café first' > ran-first"
SECOND = "printf '%s' second > ran-second"
SUGGESTIONS = [dict(ITEMS[0], command=FIRST), dict(ITEMS[1], command=SECOND), *ITEMS[2:]]
HELP = "This would write the second marker."

with Info(args=["--print-only"], items=SUGGESTIONS, parts=[HELP]) as s:
    s.open(index=1)
    s.expect(HELP)
    s.expect("q/Esc/Enter to exit")
    assert len(s.requests) == 2, s.requests
    prompt = "\n".join(message["content"] for message in s.requests[1]["messages"])
    assert SECOND in prompt, prompt
    assert FIRST not in prompt, prompt

    # Enter dismisses help without approving. A fresh Enter in the returned
    # selector approves its reset first item, not the item help described.
    s.leave(key="\r")
    s.send("\r")
    assert s.finish() == 0, s.text
    assert len(s.requests) == 2, s.requests
    assert s.stdout == (FIRST + "\n").encode(), s.stdout
    for marker in ("ran-first", "ran-second"):
        assert not (s.root / marker).exists(), f"unexpected execution: {marker}"

print("OK: help describes the second item, then print-only prints the reset first item")
