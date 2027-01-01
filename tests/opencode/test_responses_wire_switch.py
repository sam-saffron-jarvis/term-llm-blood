#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_switch.py /absolute/path/to/term-llm."""

from pathlib import Path
import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, answer, resp


def check(binary):
    chat = ("glm-5.4", "low", "/fixture/oc/chat/completions")
    responses = ("gpt-6-luna", "high", "/fixture/oc/responses")
    initial = "opencode-go:glm-5.4-low"
    switched = "opencode-go:gpt-6-luna-high"
    turns = [
        (chat, "Remember the orchard.", "Orchard noted."),
        (responses, "What place did I mention?", "You mentioned the orchard."),
        (chat, "Where should we meet?", "Meet me at the orchard."),
    ]
    timeout = 30
    with OC(binary) as f:
        f.catalog = {"data": [{"id": chat[0]}, {"id": responses[0]}]}
        f.turns = [answer(turns[0][2]), resp(turns[1][2]), answer(turns[2][2])]
        args = [str(f.binary), "chat", "--no-session", "--tools", "none", "-p", initial]
        env = dict(f.env, TERM="xterm-256color", LC_ALL="C.UTF-8", NO_COLOR="1")
        tty = Terminal(f.binary, args, env, f.root, 30, 120)
        try:
            tty.expect_idle(timeout=timeout)
            for index, (target, prompt, reply) in enumerate(turns, 1):
                if index > 1:
                    selector = switched if target == responses else initial
                    tty.send(f"/model {selector}\r".encode())
                    tty.expect(f"Switched model to {selector}", timeout=timeout)
                    assert len(f.posts) == index - 1, f.posts
                tty.send(f"{prompt}\r".encode())
                tty.expect_idle(timeout=timeout)
                assert reply in tty.screen(), tty.screen()
            tty.send(b"/quit\r")
            tty.finish(timeout=timeout)
        finally:
            tty.close()

        assert len(f.posts) == len(turns), f.posts
        history = []
        for post, ((model, effort, path), prompt, reply) in zip(f.posts, turns):
            body = post["body"]
            assert post["path"] == path, post
            assert body["model"] == model, body
            if path == responses[2]:
                assert body["reasoning"]["effort"] == effort, body
                messages = body["input"]
            else:
                assert body["reasoning_effort"] == effort, body
                messages = body["messages"]
            history.append(("user", prompt))
            actual = [
                (msg["role"], msg["content"]) for msg in messages
                if msg.get("role") not in ("system", "developer")
            ]
            assert actual == history, (actual, history)
            history.append(("assistant", reply))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: PTY /model switches between native OpenCode Go protocols and preserves history")
