#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_chat.py /absolute/path/to/term-llm."""

import sys

from chat_session_fixture import Screen, Terminal
from opencode_fixture import OC, answer, call


MODEL = "kimi-k3.1-pro-fast"
REASONING = "A13PrivateReasoningMarker"
FILE_LINE = "Wharf 103 is open."
FINAL = "The ferry is ready."


class RecordingScreen(Screen):
    def __init__(self, rows, cols):
        super().__init__(rows, cols)
        self.output = []

    def feed(self, text):
        self.output.append(text)
        super().feed(text)


def check(binary):
    with OC(binary) as f:
        (f.root / "wharf.txt").write_text(FILE_LINE + "\n", encoding="utf-8")
        f.turns = [call("read_file", {"path": "wharf.txt"}, reasoning=REASONING), answer(FINAL)]
        argv = [
            str(f.binary), "chat", "--no-session", "--tools", "read_file",
            "-p", f"opencode-go:{MODEL}-high",
        ]
        tty = Terminal(f.binary, argv, dict(f.env, TERM="xterm-256color"), f.root, 30, 120)
        screen = RecordingScreen(30, 120)
        tty.frame = screen
        try:
            tty.expect_idle(timeout=10)
            tty.send(b"Which wharf is open?\r")
            tty.expect_idle(timeout=12)
            rendered = tty.screen()
            assert FINAL in rendered and REASONING not in rendered, rendered
            tty.send(b"/quit\r")
            tty.finish(timeout=10)
            tty.screen()  # Drain output to check for reasoning that a redraw may have erased.
            assert REASONING not in "".join(screen.output), "reasoning leaked to the PTY"
        finally:
            tty.close()

        assert len(f.posts) == 2, f.requests
        for post in f.posts:
            assert post["path"] == "/fixture/oc/chat/completions", post
            assert post["body"]["model"] == MODEL, post["body"]
        assistant, result = f.posts[1]["body"]["messages"][-2:]
        assert assistant["role"] == "assistant" and assistant.get("reasoning_content") == REASONING, assistant
        assert REASONING not in (assistant.get("content") or ""), assistant
        assert result["role"] == "tool" and FILE_LINE in result["content"], result


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native Kimi PTY chat replays private reasoning and renders only the visible answer")
