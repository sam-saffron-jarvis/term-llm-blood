#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_alias.py ./term-llm."""

from chat_driver import Chat


first = "Remembered answer"
after = "Alive after view"

with Chat(turns=[[first], [after]], gap=0) as s:
    # Establish a conversation so the transcript has real content.
    s.send("remember this question\r")
    s.expect(first)
    assert len(s.requests) == 1, s.requests
    s.read(.1)
    before = len(s.requests)

    # /view is an alias for the Transcript panel, not a chat turn.
    s.send("/view\r")
    s.expect("Transcript")
    # The transcript shows the earlier exchange instead of a blank/other panel.
    s.expect(first)
    s.read(.1)
    assert len(s.requests) == before, s.requests
    assert s.code is None, s.code

    # q closes the panel without sending, exiting, or typing into the draft.
    s.send("q")
    s.read(.15)
    assert len(s.requests) == before, s.requests
    assert s.code is None, s.code

    # The chat stays interactive and the follow-up is the exact draft.
    s.send("after view\r")
    s.expect(after)
    assert len(s.requests) == before + 1, s.requests
    messages = s.requests[-1]["messages"]
    assert messages[-1] == {"role": "user", "content": "after view"}, messages
    joined = "\n".join(m["content"] for m in messages)
    assert "/view" not in joined, messages
    assert "remember this question" in joined, messages
    assert s.code is None, s.code
    assert s.quit() == 0

print("OK test_inspect_alias")
