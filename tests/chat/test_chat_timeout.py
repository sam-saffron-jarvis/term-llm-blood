#!/usr/bin/env python3
"""An initial --prompt turn times out, then slash quit restores the terminal:
python3 -B tests/chat/test_chat_timeout.py ./term-llm."""

import os
import pty
import re
import termios
import time

from chat_driver import Chat


PROMPT = "Slow first question"
LATE = "Ready"
START = 2.0
DEC_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


def default_termios():
    # Chat has already painted when it returns, so sample an untouched PTY.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def assert_restored(s, before, label):
    after = termios.tcgetattr(s.fd)
    assert after == before, (label, "termios not restored", before, after)
    modes = [(params.split(b";"), action) for params, action in DEC_MODE.findall(s.raw)]
    for mode, entered, restored in ((b"1049", b"h", b"l"), (b"25", b"l", b"h"),
                                    (b"2004", b"h", b"l")):
        actions = [action for params, action in modes if mode in params]
        if mode == b"2004" and entered not in actions:
            continue
        assert entered in actions and actions[-1] == restored, (label, mode, actions)


def wait_requests(s, count, timeout=5):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-600:])


def pump(s, duration):
    end = time.monotonic() + duration
    while (left := end - time.monotonic()) > 0:
        s.read(min(left, .05))


def main():
    before = default_termios()
    with Chat(args=("--prompt", PROMPT, "--timeout", "1s"),
              turns=[[LATE]], start=START, gap=.06, cols=80, rows=24,
              env=None, config_suffix="") as s:
        flags = termios.tcgetattr(s.fd)[3]
        assert flags & (termios.ICANON | termios.ECHO) == 0, ("chat not raw", flags)

        wait_requests(s, 1)
        request = s.requests[0]
        assert request.get("stream") is True, request
        users = [m for m in request.get("messages", []) if m.get("role") == "user"]
        assert [m.get("content") for m in users] == [PROMPT], users

        s.expect(PROMPT)
        # The 1s deadline beats the delayed fixture response.
        s.expect("chat timeout: deadline exceeded", timeout=5)
        assert LATE not in s.text, s.text[-600:]

        # Stay alive past the delayed send without accepting late text or retrying.
        pump(s, 1.6)
        assert LATE not in s.text, ("late reply leaked after timeout", s.text[-600:])
        assert len(s.requests) == 1, ("timeout triggered a retry", s.requests)

        # The timeout must leave the interactive session, not just clean up on exit.
        flags = termios.tcgetattr(s.fd)[3]
        assert flags & (termios.ICANON | termios.ECHO) == 0, (
            "chat left raw mode after timeout", flags)
        assert s.raw.rfind(b"\x1b[?1049h") > s.raw.rfind(b"\x1b[?1049l"), (
            "chat left the alternate screen after timeout", s.raw[-300:])

        status = s.quit()
        assert status == 0, (status, s.text[-600:])
        assert len(s.requests) == 1, ("/quit sent a request", s.requests)
        assert LATE not in s.text, ("late reply leaked before quit", s.text[-600:])
        assert_restored(s, before, "timeout then /quit")

    print("OK: timeout bounds the initial prompt and slash quit restores the terminal")


if __name__ == "__main__":
    main()
