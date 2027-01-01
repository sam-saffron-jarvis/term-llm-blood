#!/usr/bin/env python3
"""Two spawn_script rounds persist scratch state across cells:
python3 -B tests/codemode/test_code_multi.py ./term-llm."""

import time

from chat_driver import Chat
from cell_fixture import cell_receipt


PROMPT = "store a scratch marker, then read it back"
ANSWER = "marker recovered: alpha"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-600:])


def tool_receipt(request, call_id, output):
    messages = request["messages"]
    assert messages[-2]["role"] == "assistant", messages[-3:]
    calls = messages[-2].get("tool_calls") or []
    assert [c["id"] for c in calls] == [call_id], calls
    assert calls[0]["function"]["name"] == "spawn_script", calls
    assert messages[-1]["role"] == "tool", messages[-3:]
    assert messages[-1]["tool_call_id"] == call_id, messages[-1]
    data = cell_receipt(messages[-1]["content"])
    assert data["status"] == "completed", data
    assert not data.get("error"), data
    assert data["output"] == output, data
    assert isinstance(data["cell_id"], str) and data["cell_id"], data
    return data


turns = [
    {"calls": [("c1", "spawn_script",
                {"code": "store('scratch_marker', 'alpha'); return 'stored'"})]},
    {"calls": [("c2", "spawn_script",
                {"code": "return load('scratch_marker')"})]},
    [ANSWER],
]

with Chat(args=("--tools", "spawn_script"), turns=turns, gap=0) as s:
    s.send(PROMPT + "\r")
    wait_requests(s, 1)
    tools = [t["function"]["name"] for t in s.requests[0].get("tools") or []]
    assert "spawn_script" in tools, s.requests[0]
    assert s.requests[0]["messages"][-1] == {"role": "user", "content": PROMPT}

    wait_requests(s, 2)
    tool_receipt(s.requests[1], "c1", "stored")
    assert [m for m in s.requests[1]["messages"] if m["role"] == "user"] == [
        {"role": "user", "content": PROMPT}
    ], s.requests[1]["messages"]

    s.expect(ANSWER)
    wait_requests(s, 3)
    tool_receipt(s.requests[2], "c2", "alpha")
    messages = s.requests[2]["messages"]
    tail = messages[-4:]
    assert [m["role"] for m in tail] == [
        "assistant", "tool", "assistant", "tool"
    ], tail
    assert [m["tool_call_id"] for m in tail if m["role"] == "tool"] == [
        "c1", "c2"
    ], tail
    assert [m for m in messages if m["role"] == "user"] == [
        {"role": "user", "content": PROMPT}
    ], messages
    s.read(.15)
    assert len(s.requests) == 3, s.requests
    assert s.quit() == 0, s.text[-600:]
