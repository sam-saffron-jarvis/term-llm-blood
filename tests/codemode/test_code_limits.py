#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_limits.py ./term-llm."""

import time

from chat_driver import Chat


answers = ["Still here"]

with Chat(turns=[[answer] for answer in answers]) as s:
    # An endless arithmetic loop is harmful to wait on: /code must bound it.
    started = time.monotonic()
    s.send("/code let x = 0; while (true) { x = (x + 1) % 1000; }\r")
    s.expect("Error", timeout=5)
    elapsed = time.monotonic() - started
    assert elapsed < 5, elapsed
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # The local command path still works after a timed-out cell.
    s.send("/code return 6*7\r")
    s.expect("42")
    assert len(s.requests) == 0, s.requests
    s.read(.1)

    # Normal chat remains usable; the local code transcript is not sent.
    s.send("still there\r")
    s.expect(answers[0])
    assert len(s.requests) == 1, s.requests
    messages = s.requests[0]["messages"]
    assert messages[-1] == {"role": "user", "content": "still there"}, messages
    assert all("while (true)" not in str(m.get("content", "")) for m in messages), messages
