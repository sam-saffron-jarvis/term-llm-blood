#!/usr/bin/env python3
"""Two native ChatGPT turns on a PTY; run with python3 -B tests/providers/test_chatgpt_chat.py ./term-llm."""

import errno
import fcntl
import os
import pty
import select
import struct
import subprocess
import termios
from time import monotonic

from chat_driver import _visible
from chatgpt_driver import GPT


PROMPTS = ("Remember the orchard.", "What did I ask you to remember?")
ANSWERS = ("Orchard noted.", "You asked me to remember the orchard.")


def expect(master, *needles):
    """Wait for a fresh frame, allowing the answer to arrive before the idle footer."""
    deadline = monotonic() + 8
    raw = bytearray()
    while (remaining := deadline - monotonic()) > 0:
        if not select.select([master], [], [], remaining)[0]:
            break
        try:
            chunk = os.read(master, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            break
        if not chunk:
            break
        raw.extend(chunk)
        text = _visible(raw)
        if all(needle in text for needle in needles):
            return
    raise AssertionError((needles, _visible(raw)[-1200:]))


def check():
    with GPT() as g:
        g.turns = list(ANSWERS)
        master, slave = pty.openpty()
        child = None
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
            child = subprocess.Popen(
                [g.binary, "chat", "--provider", "chatgpt", "--no-search", "--no-spinner"],
                cwd=g.root, env={**g.env, "TERM": "xterm-256color"},
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            )
            os.close(slave)
            slave = None

            expect(master, "gpt-6.2-sol-medium\n")
            assert not g.requests, g.requests
            for prompt, answer, footer in zip(
                PROMPTS, ANSWERS, ("gpt-6.2-sol-medium\n", "gpt-6.2-sol-medium\n"),
            ):
                os.write(master, (prompt + "\r").encode())
                expect(master, answer, footer)

            os.write(master, b"/quit\r")
            assert child.wait(timeout=5) == 0, child.returncode
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()
            if slave is not None:
                os.close(slave)
            os.close(master)

        assert len(g.requests) == 2, g.requests
        first, second = g.requests
        for request in g.requests:
            assert request["model"] == "gpt-6.2-sol", request
            assert request["reasoning"]["effort"] == "medium", request
        assert [(m["role"], m["content"]) for m in first["input"]] == [
            ("developer", "You are a helpful assistant."), ("user", PROMPTS[0]),
        ], first
        assert [(m["role"], m["content"]) for m in second["input"]] == [
            ("developer", "You are a helpful assistant."), ("user", PROMPTS[0]), ("assistant", ANSWERS[0]), ("user", PROMPTS[1]),
        ], second


if __name__ == "__main__":
    check()
    print("OK: PTY ChatGPT preserves history and configured model across two turns and exits cleanly")
