#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_inspect.py ./term-llm."""

import time

from chat_driver import Chat

CTRL_O = "\x0f"
SEED = "seed the inspect test"
SEED_REPLY = "Seed reply"
DRAFT = "q"
DRAFT_REPLY = "Draft reply"
RESULT = "357"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.025)
    assert len(s.requests) == count, ("wrong request count", count, len(s.requests))
    return s.requests[count - 1]


def wait_output(s, start, text, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if text in s.text[start:]:
            return
        s.read(.025)
    raise AssertionError((text, s.text[start:][-1200:]))


def settle(s, seconds=.2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


def open_panel(s, trigger, title, expected, requests):
    start = len(s.text)
    s.send(trigger)
    wait_output(s, start, title)
    wait_output(s, start, expected)
    assert len(s.requests) == requests, ("opening panel sent a request", s.requests)
    settle(s)


def close_panel(s, key, requests, signal="Type a message"):
    start = len(s.text)
    s.send(key)
    wait_output(s, start, signal)
    assert len(s.requests) == requests, ("closing panel sent a request", s.requests)
    settle(s)


with Chat(turns=[[SEED_REPLY], [DRAFT_REPLY]], start=.08, gap=.06) as s:
    s.send(SEED + "\r")
    s.expect(SEED_REPLY)
    request = wait_requests(s, 1)
    assert request["messages"][-1] == {"role": "user", "content": SEED}, request["messages"]
    settle(s)
    before = len(s.requests)

    # /code arithmetic runs locally: its result appears in chat with no request.
    s.send("/code return 123+234\r")
    s.expect(RESULT)
    settle(s, .25)
    assert len(s.requests) == before, ("/code contacted the model", s.requests)

    # /inspect and /transcript render the local code result without sending.
    open_panel(s, "/inspect\r", "Inspector", RESULT, before)
    close_panel(s, "q", before)
    open_panel(s, "/transcript\r", "Transcript", RESULT, before)
    close_panel(s, "q", before)

    # A draft of q survives panels: q closes the panel rather than editing it.
    s.send(DRAFT)
    settle(s, .15)
    assert len(s.requests) == before, s.requests
    open_panel(s, CTRL_O, "Inspector", RESULT, before)
    start = len(s.text)
    s.send("t")
    wait_output(s, start, "Transcript")
    wait_output(s, start, RESULT)
    assert len(s.requests) == before, ("transcript switch sent a request", s.requests)
    settle(s)
    close_panel(s, "q", before, "fixture")

    # Submitting sends exactly q; the local result never enters the prompt.
    s.send("\r")
    request = wait_requests(s, before + 1)
    s.expect(DRAFT_REPLY)
    settle(s)
    assert request["messages"][-1] == {"role": "user", "content": DRAFT}, request["messages"]
    assert all(
        m["role"] in ("system", "user", "assistant") for m in request["messages"]
    ), request["messages"]
    sent = "\n".join(str(m.get("content", "")) for m in request["messages"])
    for local in (RESULT, "/code", "123+234"):
        assert local not in sent, (local, request["messages"])
    assert len(s.requests) == before + 1, s.requests

    assert s.quit() == 0, s.text[-900:]

print("OK: /code result appears locally in chat, /inspect and /transcript; q closes panels with draft intact")
