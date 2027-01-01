#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_switch.py /absolute/path/to/term-llm."""

from pathlib import Path
import sys

from chat_session_fixture import Terminal
from opencode_fixture import OC, answer


FIRST_MODEL = "glm-5.3-fast"
FIRST_EFFORT = "low"
SECOND_MODEL = "minimax-m4"
SECOND_EFFORT = "xhigh"
FIRST_PROMPT = "Remember the orchard."
FIRST_REPLY = "Orchard noted."
SECOND_PROMPT = "What place did I mention?"
SECOND_REPLY = "You mentioned the orchard."
CHAT_PATH = "/fixture/oc/chat/completions"
TIMEOUT = 30


def check(binary):
    with OC(binary) as f:
        f.catalog = {"data": [{"id": FIRST_MODEL}, {"id": SECOND_MODEL}]}
        f.turns = [answer(FIRST_REPLY), answer(SECOND_REPLY)]
        initial = f"opencode-go:{FIRST_MODEL}-{FIRST_EFFORT}"
        switched = f"opencode-go:{SECOND_MODEL}-{SECOND_EFFORT}"
        args = [str(f.binary), "chat", "--no-session", "--tools", "none", "-p", initial]
        env = dict(f.env, TERM="xterm-256color", LC_ALL="C.UTF-8", NO_COLOR="1")
        tty = Terminal(f.binary, args, env, f.root, 30, 120)
        try:
            tty.expect_idle(timeout=TIMEOUT)
            tty.send((FIRST_PROMPT + "\r").encode())
            tty.expect_idle(timeout=TIMEOUT)
            assert FIRST_REPLY in tty.screen(), tty.screen()
            assert len(f.posts) == 1, f.posts

            tty.send((f"/model {switched}\r").encode())
            tty.expect(f"Switched model to {switched}", timeout=TIMEOUT)
            assert len(f.posts) == 1, f.posts

            tty.send((SECOND_PROMPT + "\r").encode())
            tty.expect_idle(timeout=TIMEOUT)
            assert SECOND_REPLY in tty.screen(), tty.screen()
            tty.send(b"/quit\r")
            tty.finish(timeout=TIMEOUT)
        finally:
            tty.close()

        expected = [
            (CHAT_PATH, FIRST_MODEL, FIRST_EFFORT, [("user", FIRST_PROMPT)]),
            (CHAT_PATH, SECOND_MODEL, SECOND_EFFORT, [
                ("user", FIRST_PROMPT), ("assistant", FIRST_REPLY), ("user", SECOND_PROMPT),
            ]),
        ]
        actual = []
        for post in f.posts:
            body = post["body"]
            conversation = [
                (msg["role"], msg.get("content"))
                for msg in body["messages"] if msg["role"] != "system"
            ]
            actual.append((post["path"], body.get("model"), body.get("reasoning_effort"), conversation))
        assert actual == expected, (actual, expected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: PTY /model switches the native OpenCode Go model and effort without losing history")
