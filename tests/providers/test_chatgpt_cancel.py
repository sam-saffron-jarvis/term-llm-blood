#!/usr/bin/env python3
"""Cancel a stalled Responses stream: python3 -B tests/providers/test_chatgpt_cancel.py ./term-llm."""

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import termios
import time

from chatgpt_driver import GPT


FIRST = "Start a cancellable GPT turn"
NEXT = "Start a fresh GPT turn"
PARTIAL = "PartialGPTReply"
LATE = "UnexpectedLateGPTReply"
FRESH = "FreshGPTReply"
GAP = 3.0
DEC_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


def delta(text):
    return {"type": "response.output_text.delta", "output_index": 0,
            "content_index": 0, "delta": text}


def assert_request(body, prompt):
    assert body.get("stream") is True, body
    items = body["input"]
    assert items[-1].get("role") == "user", items
    assert prompt in json.dumps(items[-1].get("content")), items


def main():
    with GPT() as g:
        g.turns = [
            [delta(PARTIAL), delta(" " + LATE),
             {"type": "response.completed", "response": {"status": "completed", "output": []}}],
            FRESH,
        ]
        g.gap = GAP
        master, slave = pty.openpty()
        try:
            before = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
            raw = bytearray()

            def read(timeout):
                if select.select([master], [], [], timeout)[0]:
                    raw.extend(os.read(master, 65536))
                    return True
                return False

            def expect(marker, timeout=10, after=0):
                end = time.monotonic() + timeout
                while raw.find(marker, after) == -1 and (left := end - time.monotonic()) > 0:
                    read(min(left, .05))
                assert raw.find(marker, after) != -1, (marker, raw[-1600:])

            env = dict(g.env, TERM="xterm-256color", NO_COLOR="1")
            with subprocess.Popen([g.binary, "chat"], stdin=slave, stdout=slave, stderr=slave,
                                  cwd=g.root, env=env) as proc:
                try:
                    expect(b"gpt-6.2-sol-medium\x1b[")
                    assert termios.tcgetattr(slave)[3] & (termios.ICANON | termios.ECHO) == 0
                    os.write(master, (FIRST + "\r").encode())
                    expect(PARTIAL.encode())
                    assert len(g.requests) == 1, g.requests
                    assert_request(g.requests[0], FIRST)
                    assert LATE.encode() not in raw, raw[-1600:]

                    # Esc alone must unblock chat before the stalled stream resumes.
                    os.write(master, b"\x1b")
                    expect(b"Cancelled", timeout=GAP - .5, after=len(raw))
                    assert len(g.requests) == 1, ("cancel replayed POST", g.requests)
                    assert termios.tcgetattr(slave)[3] & (termios.ICANON | termios.ECHO) == 0
                    assert raw.rfind(b"\x1b[?1049h") > raw.rfind(b"\x1b[?1049l")

                    offset = len(raw)
                    os.write(master, (NEXT + "\r").encode())
                    expect(FRESH.encode(), after=offset)
                    expect(b"gpt-6.2-sol-medium\x1b[", after=raw.find(FRESH.encode(),offset))
                    assert len(g.requests) == 2, g.requests
                    assert_request(g.requests[1], NEXT)
                    context = json.dumps(g.requests[1]["input"])
                    assert all(text not in context for text in (FIRST, PARTIAL, LATE)), context

                    os.write(master, b"/quit\r")
                    end = time.monotonic() + 5
                    while proc.poll() is None and (left := end - time.monotonic()) > 0:
                        read(min(left, .05))
                    assert proc.poll() == 0, (proc.returncode, raw[-1600:])
                    while read(0):
                        pass
                finally:
                    if proc.poll() is None:
                        proc.kill()

            assert len(g.requests) == 2, ("unexpected POST", g.requests)
            assert LATE.encode() not in raw, raw[-1600:]
            assert termios.tcgetattr(slave) == before, "termios not restored"
            modes = [(params.split(b";"), action) for params, action in DEC_MODE.findall(raw)]
            for mode, enter, leave in ((b"1049", b"h", b"l"), (b"25", b"l", b"h"),
                                       (b"2004", b"h", b"l")):
                actions = [action for params, action in modes if mode in params]
                assert enter in actions and actions[-1] == leave, (mode, actions)
        finally:
            os.close(slave)
            os.close(master)

    print("OK: Esc cancels ChatGPT without replay, and /quit restores the terminal")


if __name__ == "__main__":
    main()
