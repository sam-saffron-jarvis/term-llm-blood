#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_mixed.py ./term-llm.

Mixed-tool chat regression through the synthetic fixture: one user turn asks the
model to call write_file (which must wait for interactive approval of its exact
arguments), then read_file (auto-read of the fixture under the chat cwd), and
finally answer. Verifies selected schemas, approval gating, stable call ids,
ordered history, on-disk write, and line-numbered read result.
"""

import json
import time

from chat_driver import Chat


WRITE_ID = "c1"
READ_ID = "c2"
PROMPT = "write then read the note"
FINAL = "Final OK"
NAME = "mixed-note.txt"
CONTENT = "mixed-first-line\nmixed-second-line"


def wait_requests(s, count, timeout=8):
    deadline = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < deadline:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-900:])


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    tools = function_tools(request)
    # Go registers manage_workspace automatically alongside file tools.
    assert set(tools) == {"write_file", "read_file", "manage_workspace"}, sorted(tools)
    write = tools["write_file"]["parameters"]
    assert write.get("type") == "object", write
    assert set(write.get("properties", {})) == {"path", "content"}, write
    assert write.get("required") == ["path", "content"], write
    read = tools["read_file"]["parameters"]
    assert read.get("type") == "object", read
    assert set(read.get("properties", {})) == {"path", "start_line", "end_line"}, read
    assert read.get("required") == ["path"], read


def check_call(call, call_id, name, args):
    assert call["id"] == call_id, call
    assert call["type"] == "function", call
    assert call["function"]["name"] == name, call
    assert json.loads(call["function"]["arguments"]) == args, call


with Chat(
    args=("--approval", "prompt", "--tools", "write_file,read_file", "--no-search"),
    turns=[
        {"calls": [(WRITE_ID, "write_file", {"path": NAME, "content": CONTENT})]},
        {"calls": [(READ_ID, "read_file", {"path": NAME})]},
        [FINAL],
    ],
    start=.08,
    gap=.06,
    cols=80,
    rows=24,
) as s:
    target = s.root / NAME
    s.send(PROMPT + "\r")

    # The write tool must be approved before any handler runs or file exists.
    s.expect("Allow write_file?", timeout=8)
    s.expect("y/n", timeout=8)
    visible = s.text
    assert "Arguments:" in visible, visible[-900:]
    assert NAME in visible, visible[-900:]
    assert "mixed-first-line" in visible, visible[-900:]
    wait_requests(s, 1)
    check_schema(s.requests[0])
    assert not target.exists(), target
    assert len(s.requests) == 1, s.requests

    s.send("y")
    s.expect(FINAL, timeout=12)
    wait_requests(s, 3)
    initial, after_write, after_read = s.requests
    for request in (after_write, after_read):
        check_schema(request)
    # read_file is an auto-read of a scoped fixture file, so it never prompts.
    assert "Allow read_file?" not in s.text, s.text[-900:]

    # The write landed in the chat cwd (s.root) with the approved exact bytes.
    assert target.is_file(), target
    assert target.read_text(encoding="utf-8") == CONTENT, target.read_text(encoding="utf-8")
    assert list(s.root.glob("*.txt")) == [target], list(s.root.iterdir())

    # Each follow-up appends one assistant call and its matching tool result.
    messages0 = initial["messages"]
    assert [m["role"] for m in messages0] == ["system", "user"], messages0
    assert messages0[-1]["content"] == PROMPT, messages0

    messages1 = after_write["messages"]
    assert messages1[:-2] == messages0, messages1
    assistant1, result1 = messages1[-2:]
    assert [assistant1["role"], result1["role"]] == ["assistant", "tool"], messages1
    calls1 = assistant1.get("tool_calls") or []
    assert len(calls1) == 1, calls1
    check_call(calls1[0], WRITE_ID, "write_file", {"path": NAME, "content": CONTENT})
    assert result1.get("tool_call_id") == WRITE_ID, result1
    write_result = result1.get("content")
    assert isinstance(write_result, str) and write_result, result1
    assert not write_result.startswith("Error"), write_result
    assert write_result == f"Created new file: {target.resolve()} ({len(CONTENT.splitlines())} lines).", write_result

    messages2 = after_read["messages"]
    assert messages2[:-2] == messages1, messages2
    assistant2, result2 = messages2[-2:]
    assert [assistant2["role"], result2["role"]] == ["assistant", "tool"], messages2
    calls2 = assistant2.get("tool_calls") or []
    assert len(calls2) == 1, calls2
    check_call(calls2[0], READ_ID, "read_file", {"path": NAME})
    assert result2.get("tool_call_id") == READ_ID, result2
    read_result = result2.get("content")
    assert isinstance(read_result, str) and read_result, result2
    assert not read_result.startswith("Error"), read_result
    # Go-compatible line-numbered output reflects the bytes just written.
    assert "1: mixed-first-line" in read_result, read_result
    assert "2: mixed-second-line" in read_result, read_result

    # Distinct ids link each call to exactly its own result, user turn once.
    assert WRITE_ID != READ_ID
    assert [m for m in messages2 if m.get("role") == "user"] == [
        {"role": "user", "content": PROMPT}
    ], messages2
    assert len(s.requests) == 3, s.requests
    s.expect_idle(timeout=6)
    assert s.quit() == 0, s.text[-900:]

print("OK: mixed write_file approval then auto read_file with stable ids and results")
