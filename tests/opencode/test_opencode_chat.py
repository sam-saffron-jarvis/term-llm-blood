#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_opencode_chat.py /absolute/path/to/term-llm."""

import os
from pathlib import Path
import pty
import sys
import termios

from chat_session_fixture import Screen, Terminal
from opencode_fixture import OC, answer


MODEL = "deepseek-v4.1-flash"
PROMPT = "Send a greeting from the fixture."
REPLY = "Chat fixture says hello."
TIMEOUT = 30


class ChatScreen(Screen):
    def __init__(self, rows, cols):
        super().__init__(rows, cols)
        self.modes = {"1049": [], "25": [], "2004": []}

    def control(self, params, op):
        if params.startswith("?") and op in ("h", "l"):
            for mode in params[1:].split(";"):
                if mode in self.modes:
                    self.modes[mode].append(op)
        super().control(params, op)


def default_termios():
    # Terminal forks its own PTY, so sample an untouched one for comparison.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def check(binary):
    before = default_termios()
    with OC(binary) as f:
        f.turns.append(answer(REPLY))
        env = dict(f.env, TERM="xterm-256color", LC_ALL="C.UTF-8", NO_COLOR="1")
        argv = [
            str(f.binary), "chat", "--no-session", "--no-search", "--tools", "none",
            "-p", f"opencode-go:{MODEL}",
        ]
        rows, cols = 30, 120
        screen = ChatScreen(rows, cols)
        tty = Terminal(f.binary, argv, env, f.root, rows, cols)
        tty.frame = screen
        try:
            tty.expect_idle(timeout=TIMEOUT)
            flags = termios.tcgetattr(tty.fd)[3]
            assert flags & (termios.ICANON | termios.ECHO) == 0, flags

            tty.send(PROMPT.encode() + b"\r")
            tty.expect_idle(timeout=TIMEOUT)
            rendered = tty.screen()
            assert REPLY in rendered, rendered

            tty.send(b"/quit\r")
            tty.finish(timeout=TIMEOUT)
            tty.screen()  # Drain any cleanup escapes still queued on the PTY.
            after = termios.tcgetattr(tty.fd)
            assert after == before, ("termios not restored", before, after)
            for mode, set_op, reset_op in (("1049", "h", "l"), ("25", "l", "h"),
                                           ("2004", "h", "l")):
                actions = screen.modes[mode]
                assert set_op in actions and actions[-1] == reset_op, (mode, actions)
        finally:
            tty.close()

        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ], requests
        post, = f.posts
        body = post["body"]
        assert body.get("model") == MODEL and body.get("stream") is True, body
        assert not body.get("tools"), body
        user_texts = [m.get("content") for m in body["messages"] if m.get("role") == "user"]
        assert user_texts == [PROMPT], user_texts


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: helperless opencode-go PTY chat shows one reply and restores the terminal")
