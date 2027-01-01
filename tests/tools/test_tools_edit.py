#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_edit.py ./term-llm.

Integrated chat regression for the Blood edit_file tool: a unique old_text
replaces exactly once and reports success, while an ambiguous old_text fails
without modifying the file. Approval must show the exact call arguments.
"""

import json
from pathlib import Path
import time

from chat_driver import Chat


PROMPT = "Edit the note."
FINAL = "Final OK"
UNIQUE_ARGS = {
    "path": "note.txt",
    "old_text": "beta line",
    "new_text": "BETA 42",
}
AMBIGUOUS_ARGS = {
    "path": "note.txt",
    "old_text": "alpha line",
    "new_text": "X",
}
INITIAL = "alpha line\nbeta line\nalpha line\n"
AFTER_UNIQUE = "alpha line\nBETA 42\nalpha line\n"


def wait_requests(s, count, timeout=6):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def edit_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "edit_file" in tools, sorted(tools)
    parameters = tools["edit_file"].get("parameters") or {}
    assert parameters.get("type") == "object", parameters
    properties = parameters.get("properties") or {}
    for key in ("path", "old_text", "new_text"):
        assert properties.get(key, {}).get("type") == "string", parameters
    assert set(parameters.get("required") or []) == {"path", "old_text", "new_text"}, parameters
    assert parameters.get("additionalProperties") is False, parameters


def check_approval(s, args):
    visible = s.text
    assert "Allow edit_file?" in visible, visible[-900:]
    assert "Arguments:" in visible, visible[-900:]
    for key in args:
        assert f'"{key}"' in visible, (key, visible[-900:])
    for value in args.values():
        assert json.dumps(value) in visible, (value, visible[-900:])


def check_call_result(messages, args, expected_id):
    assistant, result = messages[-2:]
    assert [assistant.get("role"), result.get("role")] == ["assistant", "tool"], messages
    calls = assistant.get("tool_calls") or []
    assert len(calls) == 1, calls
    call = calls[0]
    assert call["id"] == expected_id, call
    assert call["type"] == "function", call
    assert call["function"]["name"] == "edit_file", call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert result.get("tool_call_id") == expected_id, result
    content = result.get("content")
    assert isinstance(content, str) and content, result
    return content


def check():
    turns = [
        {"calls": [("c1", "edit_file", UNIQUE_ARGS)]},
        {"calls": [("c2", "edit_file", AMBIGUOUS_ARGS)]},
        [FINAL],
    ]
    with Chat(args=("--approval", "prompt", "--tools", "edit_file"), turns=turns,
              start=.08, gap=.06, cols=80, rows=24) as s:
        note = s.root / "note.txt"
        note.write_text(INITIAL, encoding="utf-8")

        s.send(PROMPT + "\r")
        s.expect("Allow edit_file?")
        s.expect("y/n")
        check_approval(s, UNIQUE_ARGS)
        wait_requests(s, 1)
        edit_schema(s.requests[0])
        # Approval is required before any edit happens.
        assert note.read_bytes() == INITIAL.encode("utf-8"), note.read_bytes()

        # Approve only the unique edit; it must apply before the next call.
        s.send("y")
        s.expect("Allow edit_file?")
        s.expect("y/n")
        wait_requests(s, 2)
        # Both prompts are now in scrollback; the second shows the ambiguous args.
        assert json.dumps(AMBIGUOUS_ARGS["old_text"]) in s.text, s.text[-900:]
        assert json.dumps(AMBIGUOUS_ARGS["new_text"]) in s.text, s.text[-900:]
        after_unique = note.read_bytes()
        assert after_unique == AFTER_UNIQUE.encode("utf-8"), after_unique

        # Approve the ambiguous edit; it must fail and leave bytes untouched.
        s.send("y")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 3)
        assert note.read_bytes() == after_unique, note.read_bytes()

        initial, first, second = s.requests
        edit_schema(first)
        edit_schema(second)
        assert first["messages"][:-2] == initial["messages"], first["messages"]
        assert second["messages"][:-2] == first["messages"], second["messages"]
        success = check_call_result(first["messages"], UNIQUE_ARGS, "c1")
        assert success.startswith("Edited file: replaced "), success
        assert "replaced 1 lines with 1 lines" in success, success
        failure = check_call_result(second["messages"], AMBIGUOUS_ARGS, "c2")
        lower = failure.lower()
        assert not failure.startswith("Edited "), failure
        assert "replaced" not in lower, failure
        assert lower.startswith("error") or any(
            token in lower for token in ("unique", "ambiguous", "multiple", "more than one")
        ), failure
        assert [m for m in second["messages"] if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], second["messages"]
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat edit_file approves exact args, applies unique edit once, and keeps file unchanged on ambiguous error")
