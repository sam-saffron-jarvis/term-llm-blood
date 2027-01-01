#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_write.py ./term-llm.

Integrated chat regression for write_file: a model-issued write_file call must
be gated by an exact approval prompt, nothing may be written before the user
answers y, approval writes the exact bytes relative to the chat cwd, and a
denial leaves an existing file untouched while returning a tool error.
"""

import json
import stat
import time

from ask_driver import Ask, tool
from chat_driver import Chat


CALL_ID = "write-call-1"
DENY_ID = "write-call-2"
PROMPT = "Write the requested fixture file."
APPROVED = "APPROVED OK"
DENIED = "DENIED OK"
RELATIVE_PATH = "notes/write-target.txt"
CONTENT = "alpha write line\nbeta exact 42\n\ntrailing spaces  \n"
ORIGINAL = "keep-this-content\n"


def wait_requests(s, count, timeout=6):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def assert_write_schema(request):
    tools = {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }
    assert "write_file" in tools, sorted(tools)
    schema = tools["write_file"]["parameters"]
    assert schema.get("type") == "object", schema
    properties = schema.get("properties") or {}
    assert properties.get("path", {}).get("type") == "string", schema
    assert properties.get("content", {}).get("type") == "string", schema
    assert set(schema.get("required") or []) == {"path", "content"}, schema
    assert schema.get("additionalProperties") is False, schema


def assert_tool_round(request, call_id, path, content):
    messages = request["messages"]
    assert len(messages) >= 2, messages
    assistant, result = messages[-2:]
    assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
    calls = assistant.get("tool_calls") or []
    assert len(calls) == 1, calls
    call = calls[0]
    assert call["id"] == call_id, call
    assert call["type"] == "function", call
    assert call["function"]["name"] == "write_file", call
    assert json.loads(call["function"]["arguments"]) == {
        "path": path,
        "content": content,
    }, call
    assert result.get("tool_call_id") == call_id, result
    return result.get("content")


def check_approval():
    with Chat(
        args=("--approval", "prompt", "--tools", "write_file"),
        turns=[
            {"calls": [(CALL_ID, "write_file",
                        {"path": RELATIVE_PATH, "content": CONTENT})]},
            [APPROVED],
        ],
        start=.08,
        gap=.06,
        cols=80,
        rows=24,
    ) as s:
        target = s.root / RELATIVE_PATH
        assert not target.exists(), target
        s.send(PROMPT + "\r")
        s.expect("Allow write_file?")
        s.expect("y/n")
        visible = s.text
        assert "Arguments:" in visible, visible[-1200:]
        assert "write-target.txt" in visible, visible[-1200:]
        assert "alpha write line" in visible, visible[-1200:]
        assert "beta exact 42" in visible, visible[-1200:]

        # Before y the handler must not have run: no target, no parent
        # directory, and no follow-up provider request with a tool result.
        assert len(s.requests) == 1, s.requests
        assert not target.exists(), target
        assert not target.parent.exists(), target.parent

        s.send("y")
        s.expect(APPROVED, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests
        assert_write_schema(initial)
        assert_write_schema(followup)
        result = assert_tool_round(followup, CALL_ID, RELATIVE_PATH, CONTENT)
        assert result == f"Created new file: {target.resolve()} (4 lines).", result
        assert stat.S_IMODE(target.stat().st_mode) == 0o644
        assert target.is_file(), target
        assert target.read_bytes() == CONTENT.encode("utf-8"), target.read_bytes()
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


def check_denial():
    with Chat(
        args=("--approval", "prompt", "--tools", "write_file"),
        turns=[
            {"calls": [(DENY_ID, "write_file",
                        {"path": "protected.txt", "content": "REPLACED\n"})]},
            [DENIED],
        ],
        start=.08,
        gap=.06,
        cols=80,
        rows=24,
    ) as s:
        target = s.root / "protected.txt"
        target.write_text(ORIGINAL, encoding="utf-8")
        s.send(PROMPT + "\r")
        s.expect("Allow write_file?")
        s.expect("y/n")
        visible = s.text
        assert "protected.txt" in visible, visible[-1200:]
        assert len(s.requests) == 1, s.requests
        assert target.read_text(encoding="utf-8") == ORIGINAL

        s.send("n")
        s.expect(DENIED, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests
        assert_write_schema(initial)
        result = assert_tool_round(followup, DENY_ID, "protected.txt",
                                   "REPLACED\n")
        assert isinstance(result, str) and result.strip(), result
        lower = result.lower()
        assert any(word in lower for word in (
            "denied", "not approved", "rejected", "cancel", "permission"
        )), result
        # Denial must preserve the existing file byte-for-byte.
        assert target.read_bytes() == ORIGINAL.encode("utf-8"), target.read_bytes()
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


def check_overwrite():
    target = "script.sh"
    turns = [[tool(id="overwrite", name="write_file", arguments=json.dumps({
        "path": target, "content": "new\r\nlast",
    }))], [APPROVED]]
    with Ask(args=("--tools", "write_file", "--yolo"),
             files={target: "1\r\n2\r\n3\r\n"}, turns=turns) as s:
        path = s.root / target
        path.chmod(0o751)
        assert s.finish(timeout=8) == 0, (s.stdout, s.stderr)
        result = s.requests[-1]["messages"][-1]["content"]
        assert result == f"Updated {path.resolve()}: 3 lines -> 2 lines.", result
        assert path.read_bytes() == b"new\r\nlast"
        assert stat.S_IMODE(path.stat().st_mode) == 0o751


if __name__ == "__main__":
    check_approval()
    check_denial()
    check_overwrite()
    print("OK: chat write_file approval shows args, writes exact content after y, "
          "and denial preserves the file")
