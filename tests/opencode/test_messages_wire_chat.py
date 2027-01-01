#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_chat.py /absolute/path/to/term-llm."""

import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, mcall, msg


def check(binary):
    args = {"path": "harbor.txt", "start_line": 1, "end_line": 1}
    call_id = "toolu_harbor_read"
    file_line = "Harbor fixture marker: pier 17."
    prompt, intro, final = "Read line 1 of harbor.txt.", "I'll read the harbor notes.", "Pier 17 is listed."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        # Put text and tool use in one assistant turn to exercise block grouping.
        text_events = [e for e in msg(intro) if e["type"].startswith("content_block_")]
        tool_events = mcall("read_file", args, ident=call_id)
        turn = [tool_events[0], *text_events, *(
            dict(e, index=e["index"] + 1) if "index" in e else e for e in tool_events[1:]
        )]
        f.turns = [turn, msg(final)]
        argv = [str(f.binary), "chat", "--no-session", "--tools", "read_file",
                "-p", "opencode-go:qwen4-max-low"]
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
            assert post["path"] == "/fixture/oc/messages/v1/messages", post
            assert post["body"]["model"] == "qwen4-max", post["body"]
            assert post["headers"].get("x-opencode-session") == session, post

        user = {"role": "user", "content": [{"type": "text", "text": prompt}]}
        assert first["body"]["messages"] == [user], first["body"]
        messages = followup["body"]["messages"]
        assert messages == [user, {"role": "assistant", "content": [
            {"type": "text", "text": intro},
            {"type": "tool_use", "id": call_id, "name": "read_file", "input": args},
        ]}, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": "1: " + file_line},
        ]}], messages


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Qwen PTY chat groups Messages tool replay and renders the answer")
