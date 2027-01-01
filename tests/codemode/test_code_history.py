#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_history.py ./term-llm."""

from chat_driver import Chat


def message(role, content):
    return {"role": role, "content": content}


answers = [
    "First answer from model.",
    "Second answer from model.",
    "Third answer from model.",
]

with Chat(turns=[[answer] for answer in answers], gap=0) as s:
    s.send("first genuine prompt\r")
    s.expect(answers[0])
    assert len(s.requests) == 1, s.requests

    s.send("second genuine prompt\r")
    s.expect(answers[1])
    assert len(s.requests) == 2, s.requests
    s.read(.1)

    # Manual /code runs locally: the output is visible but never a model turn.
    s.send("/code return 123+234\r")
    s.expect("357")
    s.read(.1)
    assert len(s.requests) == 2, s.requests
    assert not any(m.get("role") == "code" for m in s.requests[0]["messages"])
    assert not any(m.get("role") == "code" for m in s.requests[1]["messages"])

    s.send("third genuine prompt\r")
    s.expect(answers[2])
    assert len(s.requests) == 3, s.requests
    request = s.requests[2]
    expected = [
        message("system", "You are a helpful assistant."),
        message("user", "first genuine prompt"),
        message("assistant", answers[0]),
        message("user", "second genuine prompt"),
        message("assistant", answers[1]),
        message("user", "third genuine prompt"),
    ]
    assert request["messages"] == expected, (request["messages"], expected)
    joined = "\n".join(m["content"] for m in request["messages"])
    for local in ("/code", "123+234", "357"):
        assert local not in joined, (local, request["messages"])
    assert all(m["role"] in ("system", "user", "assistant") for m in request["messages"])

    s.send("/quit\r")
    assert s.finish(timeout=5) == 0, s.text
    assert len(s.requests) == 3, s.requests

print("OK: manual /code output stays local and genuine history is retained")
