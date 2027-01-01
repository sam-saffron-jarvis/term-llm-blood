#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_shell.py ./term-llm [-v].

Integrated chat shell regression on the synthetic loopback fixture: a harmless
printf needs exact y approval and runs only afterwards; a file-creating command
denied with n never runs.
"""

import json
import time

from chat_driver import Chat


CALL_ID = "c1"
FINAL = "Final OK"
# Octal escapes keep the output distinct from the command shown for approval.
ALLOW_COMMAND = "printf '\\163\\150\\145\\154\\154\\055\\157\\153'"
ALLOW_OUTPUT = "shell-ok"
DENY_COMMAND = "printf 'created' > shell-denied.txt"
DENIED_FILE = "shell-denied.txt"


def wait_requests(s, count, timeout=6):
    deadline = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < deadline:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def check_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "shell" in tools, tools
    schema = tools["shell"].get("parameters") or {}
    assert schema.get("type") == "object", schema
    assert schema.get("required") == ["command"], schema
    assert "command" in (schema.get("properties") or {}), schema


def check_replay(initial, followup, command):
    messages = followup["messages"]
    assert messages[:-2] == initial["messages"], messages
    assistant, result = messages[-2:]
    assert [assistant.get("role"), result.get("role")] == ["assistant", "tool"], messages
    calls = assistant.get("tool_calls") or []
    assert len(calls) == 1, calls
    call = calls[0]
    assert call.get("id") == CALL_ID, call
    assert call.get("type") == "function", call
    assert call.get("function", {}).get("name") == "shell", call
    assert json.loads(call["function"]["arguments"]) == {"command": command}, call
    assert result.get("tool_call_id") == CALL_ID, result
    return result.get("content") or ""


def allow_harmless_printf():
    turns = [
        {"calls": [(CALL_ID, "shell", {"command": ALLOW_COMMAND})]},
        [FINAL],
    ]
    with Chat(args=("--approval", "prompt", "--tools", "shell"), turns=turns, start=.08, gap=.06) as s:
        s.send("Run the harmless printf check.\r")
        s.expect("Allow shell?")
        s.expect("y/n")
        visible = s.text
        assert "command" in visible and "printf" in visible, visible[-900:]
        assert ALLOW_OUTPUT not in visible, ("ran before approval", visible[-900:])
        wait_requests(s, 1)
        check_schema(s.requests[0])
        s.read(.15)
        assert len(s.requests) == 1, ("ran before approval", s.requests)
        s.send("y")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        content = check_replay(s.requests[0], s.requests[1], ALLOW_COMMAND)
        assert ALLOW_OUTPUT in content, content
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


def deny_file_create():
    turns = [
        {"calls": [(CALL_ID, "shell", {"command": DENY_COMMAND})]},
        [FINAL],
    ]
    with Chat(args=("--approval", "prompt", "--tools", "shell"), turns=turns, start=.08, gap=.06) as s:
        created = s.root / DENIED_FILE
        assert not created.exists(), created
        s.send("Try to create a file.\r")
        s.expect("Allow shell?")
        s.expect("y/n")
        visible = s.text
        assert "printf" in visible and DENIED_FILE in visible, visible[-900:]
        wait_requests(s, 1)
        check_schema(s.requests[0])
        s.read(.15)
        assert len(s.requests) == 1, ("ran before denial", s.requests)
        assert not created.exists(), ("created before denial", created)
        s.send("n")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        content = check_replay(s.requests[0], s.requests[1], DENY_COMMAND)
        lowered = content.lower()
        assert any(word in lowered for word in ("denied", "deny", "not approved", "rejected")), content
        assert not created.exists(), ("denied command ran", created)
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    allow_harmless_printf()
    deny_file_create()
    print("OK: chat shell allows approved printf, denies file creation, and never runs early")
