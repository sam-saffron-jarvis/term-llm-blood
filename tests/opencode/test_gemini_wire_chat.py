#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_chat.py /absolute/path/to/term-llm."""

import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, gcall, gem


def check(binary):
    args = {"path": "harbor.txt", "start_line": 1, "end_line": 1}
    call_id = "call_harbor_read"
    file_line = "Harbor fixture marker: pier 17."
    prompt, final = "Read line 1 of harbor.txt.", "Pier 17 is listed."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        f.turns = [gcall("read_file", args, ident=call_id), gem(final)]
        argv = [str(f.binary), "chat", "--no-session", "--tools", "read_file",
                "-p", "opencode-go:gemini-4-argon-low"]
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
        endpoint = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
        for post in f.posts:
            assert post["path"] == endpoint, post
            assert post["headers"].get("x-opencode-session") == session, post

        user = {"role": "user", "parts": [{"text": prompt}]}
        assert first["body"]["contents"] == [user], first["body"]
        contents = followup["body"]["contents"]
        assert contents == [user, {"role": "model", "parts": [{"functionCall": {
            "id": call_id, "name": "read_file", "args": args,
        }}]}, {"role": "user", "parts": [{"functionResponse": {
            "id": call_id, "name": "read_file", "response": {"output": "1: " + file_line},
        }}]}], contents


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Gemini PTY chat replays a paired tool call and renders the answer")
