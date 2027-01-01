#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_reset.py ./term-llm."""

from time import monotonic

from chat_driver import Chat


def wait_for_all(s, start, tokens, timeout=5):
    """Wait until every token has been painted after start and return that text."""
    end = monotonic() + timeout
    while True:
        body = s.text[start:]
        if all(token in body for token in tokens):
            return body
        if monotonic() >= end:
            raise AssertionError((tokens, body[-1500:]))
        s.read(.025)


def settle(s, seconds=.2):
    end = monotonic() + seconds
    while monotonic() < end:
        s.read(.025)


def ask(s, question, answer, expected_requests):
    s.send(question + "\r")
    s.expect(answer)
    end = monotonic() + 5
    while len(s.requests) < expected_requests and monotonic() < end:
        s.read(.025)
    assert len(s.requests) == expected_requests, (expected_requests, len(s.requests))
    settle(s)
    return s.requests[expected_requests - 1]


def open_panel(s, command, title, present, absent, anchor, expected_requests):
    start = len(s.text)
    s.send(command + "\r")
    body = wait_for_all(s, start, [title, *present])
    for token in present:
        assert token in body, (command, token, body[-1200:])
    for token in absent:
        assert token not in body, (command, "stale", token, body[-1200:])
    assert len(s.requests) == expected_requests, (command, len(s.requests))

    # Closing with q must repaint the conversation without sending a request.
    closing = len(s.text)
    s.send("q")
    wait_for_all(s, closing, [anchor])
    assert len(s.requests) == expected_requests, (command, "q sent a request")


first_ask, first_answer = "Quartz-orchard-991", "ALDER-REPLY-771"
new_ask, new_answer = "Renew-harbor-442", "BIRCH-REPLY-553"
clear_ask, clear_answer = "Reclear-library-664", "CEDAR-REPLY-885"

turns = [[answer] for answer in (first_answer, new_answer, clear_answer)]

with Chat(turns=turns, gap=0) as s:
    ask(s, first_ask, first_answer, 1)

    # Both panels show the first turn's question and reply.
    for command, title in (("/inspect", "Inspector"), ("/transcript", "Transcript")):
        open_panel(s, command, title, [first_ask, first_answer], [], first_answer, 1)

    # /new drops the first turn: the wire and both panels see only the new turn.
    s.send("/new\r")
    settle(s)
    request = ask(s, new_ask, new_answer, 2)
    assert [m["content"] for m in request["messages"] if m["role"] == "user"] == [new_ask], request["messages"]
    for command, title in (("/inspect", "Inspector"), ("/transcript", "Transcript")):
        open_panel(s, command, title,
                   [new_ask, new_answer], [first_ask, first_answer], new_answer, 2)

    # /clear drops the second turn as well.
    s.send("/clear\r")
    settle(s)
    request = ask(s, clear_ask, clear_answer, 3)
    assert [m["content"] for m in request["messages"] if m["role"] == "user"] == [clear_ask], request["messages"]
    for command, title in (("/inspect", "Inspector"), ("/transcript", "Transcript")):
        open_panel(s, command, title,
                   [clear_ask, clear_answer],
                   [first_ask, first_answer, new_ask, new_answer], clear_answer, 3)

    assert s.quit() == 0, s.text
    assert len(s.requests) == 3, len(s.requests)

print("OK: /new and /clear remove prior turns from Inspector and Transcript panels")
