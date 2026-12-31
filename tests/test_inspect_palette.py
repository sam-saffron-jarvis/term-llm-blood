#!/usr/bin/env python3
"""Ctrl+P palette: filter to Transcript, open it, then Esc back to chat."""

from time import monotonic

from chat_driver import Chat


def wait_for(s, predicate, *, timeout=5, since=0):
    deadline = monotonic() + timeout
    while True:
        chunk = s.text[since:]
        if predicate(chunk):
            return chunk
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise AssertionError(chunk[-1200:])
        s.read(min(0.025, remaining))


with Chat(turns=[["Ready"]], gap=0) as s:
    prompt = "palette check"
    s.send(prompt + "\r")
    s.expect("Ready")
    assert len(s.requests) == 1, s.requests
    s.read(0.1)

    since = len(s.text)
    s.send(b"\x10")
    wait_for(s, lambda text: "Commands" in text, since=since)
    s.read(0.05)
    assert len(s.requests) == 1, ("opening the palette sent a request", s.requests)

    since = len(s.text)
    s.send("transcript")
    wait_for(s, lambda text: "transcript" in text.lower(), since=since)
    s.read(0.05)

    since = len(s.text)
    s.send("\r")
    panel = wait_for(
        s,
        lambda text: "Transcript" in text and (prompt in text or "Ready" in text),
        since=since,
    )
    assert "Commands" not in panel, panel[-500:]
    assert len(s.requests) == 1, ("palette selection sent a request", s.requests)
    s.read(0.05)

    since = len(s.text)
    s.send(b"\x1b")
    back = wait_for(
        s,
        lambda text: "Type a message" in text and "fixture" in text,
        since=since,
    )
    assert "Transcript" not in back, back[-500:]
    assert len(s.requests) == 1, ("closing the panel sent a request", s.requests)
    assert s.quit() == 0, s.text[-800:]

print("OK: Ctrl+P palette filters to Transcript, opens it, and Esc returns to chat")
