#!/usr/bin/env python3
"""Run with python3 -B tests/agents/test_builtin_chat_edit.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat
from developer_context_fixture import authored_user, offers_plan


TOOL = "edit_file"
MODEL = "qwen3.5:9b"
PROMPT = "Update the workspace note."
DONE = "Fixture finished the edit check."
OLD = "status: draft"
APPROVED = "status: reviewed"
DENIED = "status: archived"
BEFORE = f"header\n{OLD}\nfooter\n".encode()
AFTER = f"header\n{APPROVED}\nfooter\n".encode()
TIMEOUT = 4


def expect_approval(tty, target, args, unchanged):
    tty.expect("y/n", timeout=TIMEOUT)
    screen = tty.screen()
    assert f"Allow {TOOL}?" in screen and "Arguments:" in screen, screen
    for value in args.values():
        assert json.dumps(value) in screen, screen
    actual = target.read_bytes()
    assert actual == unchanged, (target, actual)


def edit_result(previous, request, index, args):
    messages = request["messages"]
    assert messages[:-2] == previous["messages"], messages
    assistant, receipt = messages[-2:]
    assert assistant["role"] == "assistant" and receipt["role"] == "tool", messages
    call, = assistant["tool_calls"]
    assert call["id"] == receipt["tool_call_id"] == f"call-{index}", (call, receipt)
    assert call["function"]["name"] == TOOL, call
    assert json.loads(call["function"]["arguments"]) == args, call
    return receipt["content"]


def check(binary, root):
    with OfflineChat(binary, root, rows=30, cols=160) as fixture:
        note = fixture.cwd / "note.txt"
        note.write_bytes(BEFORE)
        approve = {"path": str(note), "old_text": OLD, "new_text": APPROVED}
        deny = {"path": str(note), "old_text": APPROVED, "new_text": DENIED}
        fixture.tool(TOOL, approve)
        fixture.tool(TOOL, deny)
        fixture.reply(DONE)

        # No --tools: the interactive built-in must supply edit_file itself.
        with fixture.launch("--approval", "prompt", "-p", f"ollama:{MODEL}", "@developer") as tty:
            tty.expect_idle(timeout=TIMEOUT)
            tty.send((PROMPT + "\r").encode())
            expect_approval(tty, note, approve, BEFORE)
            first, = fixture.requests
            assert first["model"] == MODEL, first["model"]
            user = first["messages"][-1]
            assert user["role"] == "user"
            assert authored_user(user["content"], plan=offers_plan(first)) == PROMPT
            assert any(m["role"] == "system" and "You are a developer agent" in m["content"]
                       for m in first["messages"]), first["messages"]
            assert TOOL in {entry["function"]["name"] for entry in first["tools"]
                            if entry["type"] == "function"}, first["tools"]
            tty.send(b"y")

            # A second, otherwise valid replacement must not inherit approval.
            expect_approval(tty, note, deny, AFTER)
            assert len(fixture.requests) == 2, fixture.requests
            second = fixture.requests[1]
            success = edit_result(first, second, 0, approve)
            assert success == f"Edited {note.resolve()}: replaced 1 lines with 1 lines.", success
            tty.send(b"n")

            tty.expect(DONE, timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)
            assert len(fixture.requests) == 3, fixture.requests
            refusal = edit_result(second, fixture.requests[2], 1, deny)
            assert "access denied" in refusal.lower(), refusal
            assert note.read_bytes() == AFTER, note.read_bytes()
            tty.send(b"/quit\r")
        assert note.read_bytes() == AFTER, note.read_bytes()
        assert len(fixture.requests) == 3, fixture.requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory(prefix="chat-edit-") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
    print("OK: built-in developer chat edits only with explicit approval")
