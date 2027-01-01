#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_chat.py /absolute/path/to/term-llm."""

import json
import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, rcall, resp


def check(binary):
    args = {"path": "harbor.txt", "start_line": 1, "end_line": 1}
    call_id = "call_luna_read"
    file_line = "Harbor fixture marker: pier 17."
    prompt = "Read line 1 of harbor.txt."
    final = "I checked the harbor notes."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        f.turns = [rcall("read_file", args, ident=call_id), resp(final)]
        argv = [
            str(f.binary), "chat", "--no-session", "--tools", "read_file",
            "-p", "opencode-go:gpt-6-luna-low",
        ]
        tty = Terminal(f.binary, argv, dict(f.env, TERM="xterm-256color"), f.root, 30, 120)
        try:
            tty.expect_idle(timeout=10)
            tty.send((prompt + "\r").encode())
            tty.expect(final, timeout=12)
            tty.expect_idle(timeout=12)
            tty.send(b"/quit\r")
            tty.finish(timeout=10)
        finally:
            tty.close()

        assert len(f.posts) == 2, f.requests
        first, followup = f.posts
        session = first["headers"].get("x-opencode-session", "")
        assert session.strip(), first["headers"]
        for post in f.posts:
            assert post["path"] == "/fixture/oc/responses", post
            assert post["body"]["model"] == "gpt-6-luna", post["body"]
            assert post["headers"].get("x-opencode-session") == session, post

        call, result = followup["body"]["input"][-2:]
        assert call["type"] == "function_call" and call["call_id"] == call_id, call
        assert call["name"] == "read_file" and json.loads(call["arguments"]) == args, call
        assert result == {
            "type": "function_call_output", "call_id": call_id, "output": "1: " + file_line,
        }, result


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Luna PTY chat reads a local file and replays its result over Responses")
