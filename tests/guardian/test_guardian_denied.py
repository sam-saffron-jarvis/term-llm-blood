#!/usr/bin/env python3
"""Default Auto denies a write in chat without requesting human approval."""

from guardian_fixture import DENY, WRITE, Guard


def test_default_auto_denied():
    tool, args = WRITE
    with Guard(calls=[WRITE], verdicts=[DENY], chat=True) as g:
        target = g.root / args["path"]
        assert not target.exists(), target

        # A real terminal could offer approval, but we never answer a prompt.
        history = g.chat()
        assert "FINISHED" in history, history
        assert "Allow write_file?" not in history and "y/n" not in history, history
        assert not target.exists(), "Guardian denial still created the file"
        assert len(g.reviews) == 1, g.reviews
        assert len(g.main) == 2, g.main

        messages = g.main[-1]["messages"]
        calls = [call for m in messages if m["role"] == "assistant"
                 for call in (m.get("tool_calls") or [])]
        call, = calls
        assert call["function"]["name"] == tool, call
        receipt, = [m for m in messages if m["role"] == "tool"]
        assert receipt["tool_call_id"] == call["id"], receipt
        assert receipt['content'] == (
            'Error [PERMISSION_DENIED]: guardian denied this action: Not authorized. '
            'Do not retry this action or achieve the same outcome through a workaround. '
            'Choose a materially safer alternative, or ask the user to authorize this exact action explicitly.'
        ), receipt


if __name__ == "__main__":
    test_default_auto_denied()
    print("OK: default Auto denies once, returns a tool error, and chat finishes")
