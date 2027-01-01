#!/usr/bin/env python3
"""Chat read_file ranged regression through the synthetic fixture:
python3 -B tests/tools/test_tools_read.py ./term-llm.

A model-issued read_file call with start_line/end_line must auto-read only the
requested inclusive range from the chat cwd. The follow-up carries the exact
line-numbered slice for those lines, with no out-of-range spill, truncation,
approval prompt, or workspace side effects, and both requests keep the schema.
"""

import json
import time

from chat_driver import Chat


CALL_ID = "r1"
FILE_NAME = "notes.txt"
FILE_BODY = (
    "alpha-hidden-top\n"
    "bravo selected line\n"
    "charlie selected line\n"
    "delta selected line\n"
    "epsilon-hidden-bottom\n"
    "zeta-hidden-tail\n"
)
RANGE = {"path": FILE_NAME, "start_line": 2, "end_line": 4}
EXPECTED = "2: bravo selected line\n3: charlie selected line\n4: delta selected line"
PROMPT = "Read lines 2 through 4 of notes.txt."
FINAL = "Final OK"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "read_file" in tools, sorted(tools)
    tool = tools["read_file"]
    assert "numbered" in tool["description"], tool
    schema = tool.get("parameters") or {}
    assert schema.get("type") == "object", schema
    assert schema.get("required") == ["path"], schema
    assert schema.get("additionalProperties") is False, schema
    props = schema.get("properties") or {}
    assert set(props) == {"path", "start_line", "end_line"}, schema
    assert props.get("path", {}).get("type") == "string", schema
    assert props.get("start_line", {}).get("type") == "integer", schema
    assert props.get("end_line", {}).get("type") == "integer", schema


def check():
    turns = [
        {"calls": [(CALL_ID, "read_file", RANGE)]},
        [FINAL],
    ]
    with Chat(args=("--tools", "read_file"), turns=turns, start=.08, gap=.05,
              cols=100, rows=30) as s:
        root = s.root
        fixture = root / FILE_NAME
        fixture.write_text(FILE_BODY, encoding="utf-8")
        before_entries = sorted(p.name for p in root.iterdir())
        before_bytes = fixture.read_bytes()

        s.send(PROMPT + "\r")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests

        # read_file is an auto-read tool: no approval prompt appears.
        assert "Allow read_file?" not in s.text, s.text[-900:]
        check_schema(initial)
        # Follow-up requests must not drop tools.
        check_schema(followup)

        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call["id"] == CALL_ID, call
        assert call["type"] == "function", call
        assert call["function"]["name"] == "read_file", call
        assert json.loads(call["function"]["arguments"]) == RANGE, call
        assert result.get("tool_call_id") == CALL_ID, result

        # Exact inclusive numbered slice: actual content for the requested
        # lines only, with no out-of-range spill or truncation marker.
        content = result.get("content")
        assert content == EXPECTED, content
        for hidden in ("alpha-hidden-top", "epsilon-hidden-bottom", "zeta-hidden-tail"):
            assert hidden not in content, content
            assert hidden not in s.text, (hidden, s.text[-900:])
        assert "truncated" not in content.lower(), content
        assert [m for m in messages if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], messages

        # Reading must leave the workspace untouched: no spill file or edits.
        assert fixture.read_bytes() == before_bytes
        assert sorted(p.name for p in root.iterdir()) == before_entries, (
            before_entries, sorted(p.name for p in root.iterdir()))
        assert len(s.requests) == 2, s.requests
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat read_file ranged call returns exact numbered slice without spill")
