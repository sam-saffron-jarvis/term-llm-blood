#!/usr/bin/env python3
"""Exercise streaming chat cancellation: python3 -B tests/chat/test_chat_cancel.py ./term-llm."""

import os
import pty
import re
import signal
import termios
import time

from chat_driver import Chat


FIRST_PROMPT = "Start a delayed reply"
NEXT_PROMPT = "Answer a new question"
PARTIAL = "Partial fixture reply"
LATE = "UNEXPECTEDLATECHUNK"
NEXT_REPLY = "Fresh fixture reply"
GAP = 3.0
DEC_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


def default_termios():
    # Chat has already painted when it returns, so use an untouched PTY.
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
        # Bracketed paste must be switched back off if chat enabled it.
        if mode == b"2004" and entered not in actions:
            continue
        assert entered in actions and actions[-1] == restored, (label, mode, actions)


def pump(s, duration):
    end = time.monotonic() + duration
    while (left := end - time.monotonic()) > 0:
        s.read(min(left, 0.05))


def assert_request(request, prompt, label):
    messages = request["messages"]
    assert request.get("stream") is True, (label, request)
    assert messages[-1].get("role") == "user", (label, messages)
    assert messages[-1].get("content") == prompt, (label, messages)
    assert all(LATE not in (msg.get("content") or "") for msg in messages), (label, messages)


def start_delayed_reply(s, label):
    assert termios.tcgetattr(s.fd)[3] & (termios.ICANON | termios.ECHO) == 0, label
    s.send(FIRST_PROMPT + "\r")
    s.expect(PARTIAL)
    assert LATE not in s.text, (label, s.text)
    assert len(s.requests) == 1, (label, s.requests)
    assert_request(s.requests[0], FIRST_PROMPT, label)


def main():
    before = default_termios()
    for label, key in (("Esc", b"\x1b"), ("Ctrl-C", b"\x03")):
        with Chat(turns=[[PARTIAL, " " + LATE], [NEXT_REPLY]], gap=GAP) as s:
            start_delayed_reply(s, label)
            s.send(key)
            # Give the key decoder time to recognize a lone Esc, without waiting
            # for the canceled request to complete or relying on notice wording.
            pump(s, 0.3)
            assert len(s.requests) == 1, (label, "unexpected retry", s.requests)
            s.send(NEXT_PROMPT + "\r")
            s.expect(NEXT_REPLY, timeout=GAP)
            # The reply and its SSE finish packet are delayed independently.
            # Drain past the old tail's scheduled send before checking output.
            pump(s, GAP + 0.25)
            status = s.quit()
            assert status == 0, (label, status, s.text)
            assert LATE not in s.text, (label, s.text)
            assert len(s.requests) == 2, (label, s.requests)
            assert_request(s.requests[1], NEXT_PROMPT, label)
            # The canceled exchange can remain visible in the TUI, but must
            # not contaminate the context sent for a new turn.
            context = [msg.get("content") or "" for msg in s.requests[1]["messages"]]
            assert all(FIRST_PROMPT not in text and PARTIAL not in text for text in context), (
                label, "canceled exchange leaked into the next request", context
            )
            assert_restored(s, before, label)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        with Chat(turns=[[PARTIAL, " " + LATE]], gap=GAP) as s:
            start_delayed_reply(s, sig.name)
            os.kill(s.pid, sig)
            status = s.finish(timeout=GAP)
            # The pinned Go chat runner returns its cancellation code for
            # both SIGINT and SIGTERM, not 128 plus the delivered signal.
            # Blood also restores the TTY and uses that code for HUP/QUIT.
            assert status == 130, (sig.name, status, s.text)
            assert LATE not in s.text, (sig.name, s.text)
            assert len(s.requests) == 1, (sig.name, s.requests)
            assert_restored(s, before, sig.name)

    print("OK: chat cancels in-flight streams without retry and restores the terminal")


if __name__ == "__main__":
    main()
