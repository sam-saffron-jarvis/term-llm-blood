#!/usr/bin/env python3
"""Chat spawn_script plus read_file regression through the synthetic fixture:
python3 -B tests/tools/test_tools_script.py ./term-llm.

With both tools enabled by one --tools list, a single assistant turn issues a
spawn_script cell and a read_file call together. The follow-up must replay
both tool calls with their stable ids, ordered matching tool receipts (a
completed cell JSON receipt and the exact line-numbered file text), and both
schemas still exposed on every request.
"""

import json
import time

from cell_fixture import cell_receipt
from chat_driver import Chat


SCRIPT_ID = "c1"
READ_ID = "c2"
CODE = "return 'script-wave6'"
FILE_NAME = "script-notes.txt"
FILE_BODY = "alpha-111\nbravo-茶\ncharlie-333\n"
READ_ARGS = {"path": FILE_NAME}
EXPECTED_READ = "1: alpha-111\n2: bravo-茶\n3: charlie-333\n4: "
PROMPT = "Run the cell and read script-notes.txt in this turn."
FINAL = "Final OK"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    tools = function_tools(request)
    # Code Mode adds its sibling cell tools, but both selected tools must be
    # exposed together and keep their exact Go-compatible parameter schemas.
    assert {"spawn_script", "read_file"} <= set(tools), sorted(tools)
    script = tools["spawn_script"]["parameters"]
    assert script.get("type") == "object", script
    assert script.get("required") == ["code"], script
    assert script.get("additionalProperties") is False, script
    assert script.get("properties", {}).get("code", {}).get("type") == "string", script
    read = tools["read_file"]["parameters"]
    assert read.get("type") == "object", read
    assert read.get("required") == ["path"], read
    assert read.get("additionalProperties") is False, read
    props = read.get("properties") or {}
    assert set(props) == {"path", "start_line", "end_line"}, read
    assert props.get("path", {}).get("type") == "string", read
    assert props.get("start_line", {}).get("type") == "integer", read
    assert props.get("end_line", {}).get("type") == "integer", read


def check_call(call, call_id, name, args):
    assert call["id"] == call_id, call
    assert call["type"] == "function", call
    assert call["function"]["name"] == name, call
    assert json.loads(call["function"]["arguments"]) == args, call


def check():
    turns = [
        {"calls": [
            (SCRIPT_ID, "spawn_script", {"code": CODE}),
            (READ_ID, "read_file", READ_ARGS),
        ]},
        [FINAL],
    ]
    with Chat(
        args=("--tools", "spawn_script,read_file"),
        turns=turns,
        start=.08,
        gap=.06,
        cols=100,
        rows=30,
    ) as s:
        fixture = s.root / FILE_NAME
        fixture.write_text(FILE_BODY, encoding="utf-8")
        before_entries = sorted(p.name for p in s.root.iterdir())
        before_bytes = fixture.read_bytes()

        s.send(PROMPT + "\r")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests

        # Neither tool prompts: spawn_script is the selected Code Mode cell and
        # read_file is a scoped auto-read under the chat cwd.
        assert "Allow spawn_script?" not in s.text, s.text[-900:]
        assert "Allow read_file?" not in s.text, s.text[-900:]

        check_schema(initial)
        check_schema(followup)

        # Both receipts arrive in the same follow-up request, in call order.
        messages = followup["messages"]
        assert messages[:-3] == initial["messages"], messages
        assert [m["role"] for m in messages[-3:]] == [
            "assistant", "tool", "tool"
        ], messages[-4:]
        assistant, results = messages[-3], messages[-2:]
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 2, calls
        check_call(calls[0], SCRIPT_ID, "spawn_script", {"code": CODE})
        check_call(calls[1], READ_ID, "read_file", READ_ARGS)

        script_result, read_result = results
        assert script_result.get("tool_call_id") == SCRIPT_ID, script_result
        assert read_result.get("tool_call_id") == READ_ID, read_result
        assert SCRIPT_ID != READ_ID

        # Stable spawn_script receipt: completed cell JSON with its own id.
        receipt = cell_receipt(script_result["content"])
        assert isinstance(receipt, dict), receipt
        assert receipt.get("status") == "completed", receipt
        assert not receipt.get("error"), receipt
        assert receipt.get("output") == "script-wave6", receipt
        assert isinstance(receipt.get("cell_id"), str) and receipt["cell_id"], receipt

        # Stable read_file receipt: exact numbered text for the cwd fixture.
        content = read_result.get("content")
        assert content == EXPECTED_READ, content
        assert "truncated" not in content.lower(), content

        # The single user prompt is not duplicated by the tool round.
        assert [m for m in messages if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], messages

        # Reading leaves the workspace untouched and no extra request occurs.
        assert fixture.read_bytes() == before_bytes
        assert sorted(p.name for p in s.root.iterdir()) == before_entries, (
            before_entries, sorted(p.name for p in s.root.iterdir()))
        assert len(s.requests) == 2, s.requests
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat spawn_script and read_file both run in one turn with stable receipts")
