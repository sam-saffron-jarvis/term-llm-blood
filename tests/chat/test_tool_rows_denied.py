#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_denied.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat


TOOL = "shell"
PROMPT = "Try the guarded command."
DONE = "Fixture finished the refusal check."
PAYLOAD = "denied-payload-sentinel"
MARKER_NAME = "shell-denied-marker.txt"
TIMEOUT = 8


def expect_approval(tty, args, marker):
    tty.expect("y/n", timeout=TIMEOUT)
    screen = tty.screen()
    assert "Allow shell?" in screen and "Arguments:" in screen, screen
    command = args["command"]
    # The approval frame must keep the complete exact command, not a summary.
    assert json.dumps(command) in screen, screen
    assert command in screen, screen
    compact = json.dumps(args, separators=(",", ":"))
    spaced = json.dumps(args)
    assert compact in screen or spaced in screen, screen
    assert not marker.exists(), "shell ran before the approval decision"


def expect_denied_row(screen, args):
    rows = [line.strip() for line in screen.splitlines()
            if "shell" in line and "denied" in line]
    assert len(rows) == 1, screen
    row = rows[0]
    assert row.startswith("● shell"), screen
    assert "· denied" in row, screen
    assert PROMPT in screen and DONE in screen, screen
    assert screen.index(PROMPT) < screen.index(row) < screen.index(DONE), screen
    # Collapsed after the decision: the approval payload is gone, not repeated.
    assert "Arguments:" not in screen and "y/n" not in screen, screen
    for leaked in (PAYLOAD, args["command"],
                   json.dumps(args, separators=(",", ":")), json.dumps(args)):
        assert leaked not in screen, (leaked, screen)
    return row


def check_exchange(first, second, args):
    messages = second["messages"]
    assert messages[:-2] == first["messages"], messages
    assistant, result = messages[-2:]
    assert assistant["role"] == "assistant" and result["role"] == "tool", messages
    call, = assistant["tool_calls"]
    assert call["function"]["name"] == TOOL, call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert result["tool_call_id"] == call["id"], result
    # Go shell.go returns the first 47 bytes plus an ellipsis for denied
    # commands longer than 50 bytes. The collapsed screen must still show no payload.
    receipt = result["content"]
    assert receipt == f'Error [PERMISSION_DENIED]: command not allowed: {args["command"][:47]}...', receipt
    assert args["command"] not in receipt, receipt


def check(binary, root):
    with OfflineChat(binary, root, rows=30, cols=160) as fixture:
        marker = fixture.cwd / MARKER_NAME
        args = {"command": f"printf '%s' {PAYLOAD} > {marker}"}
        assert marker.is_absolute() and not marker.exists()
        fixture.tool(TOOL, args)
        fixture.reply(DONE)
        with fixture.launch("--approval", "prompt", "--tools", TOOL) as tty:
            tty.expect_idle(timeout=TIMEOUT)
            tty.send((PROMPT + "\r").encode())
            expect_approval(tty, args, marker)
            first = fixture.wait_request(0)
            assert first["messages"][-1] == {"role": "user", "content": PROMPT}, first["messages"]
            names = [entry["function"]["name"] for entry in first.get("tools", [])
                     if entry.get("type") == "function"]
            assert TOOL in names, names
            tty.send(b"n")
            tty.expect(DONE, timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)
            expect_denied_row(tty.screen(), args)
            assert not marker.exists(), "denied shell created its marker"
            tty.send(b"/quit\r")
        assert not marker.exists(), marker.exists()
        assert len(fixture.requests) == 2, fixture.requests
        check_exchange(fixture.requests[0], fixture.requests[1], args)
        assert not marker.exists(), marker.exists()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory(prefix="denied-") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
    print("OK: denied shell stays collapsed without side effects or payload replay")
