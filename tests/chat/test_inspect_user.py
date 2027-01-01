#!/usr/bin/env python3
"""User attribution in chat: /user NAME stamps new turns, /user off stops it.

Run with: python3 -B tests/chat/test_inspect_user.py ./term-llm
"""

import json
from time import monotonic

from chat_driver import Chat


AUTHOR = "Ada"
FIRST = "first attributed prompt"
SECOND = "second attributed prompt"
THIRD = "anonymous final prompt"
REPLIES = ["answer one", "answer two", "answer three"]


def settle(s, seconds=.15):
    end = monotonic() + seconds
    while (remaining := end - monotonic()) > 0:
        s.read(min(.025, remaining))


def wait_requests(s, count, timeout=5):
    end = monotonic() + timeout
    while len(s.requests) < count and monotonic() < end:
        s.read(.025)
    assert len(s.requests) == count, (count, len(s.requests), s.text[-900:])
    return s.requests[count - 1]


def turn(s, prompt, reply, count):
    start = len(s.text)
    s.send(prompt + "\r")
    s.expect(reply, timeout=5)
    request = wait_requests(s, count)
    settle(s)
    assert s.requests[count - 1]["messages"][-1] == {
        "role": "user",
        "content": prompt,
    }, request["messages"]
    # Attribution is display-only metadata: the model never sees the name.
    assert AUTHOR not in json.dumps(request["messages"]), request["messages"]
    return s.text[start:]


def rows_mentioning(body, prompt):
    return [row for row in body.splitlines() if prompt in row]


def main():
    with Chat(turns=[[reply] for reply in REPLIES], gap=0) as s:
        # /user NAME is local and attributes subsequent turns on screen.
        mark = len(s.text)
        s.send(f"/user {AUTHOR}\r")
        end = monotonic() + 5
        while AUTHOR not in s.text[mark:] and monotonic() < end:
            s.read(.025)
        assert AUTHOR in s.text[mark:], s.text[mark:][-900:]
        settle(s)
        assert len(s.requests) == 0, s.requests

        body = turn(s, FIRST, REPLIES[0], 1)
        attributed = rows_mentioning(body, FIRST)
        assert attributed, ("prompt not rendered", body[-1200:])
        assert any(AUTHOR in row for row in attributed), (
            "attributed user turn missing its author on the rendered row",
            attributed,
        )

        # The attribution remains in force for later turns until changed.
        body = turn(s, SECOND, REPLIES[1], 2)
        attributed = rows_mentioning(body, SECOND)
        assert attributed, ("second prompt not rendered", body[-1200:])
        assert any(AUTHOR in row for row in attributed), (
            "later user turn lost its author before /user off",
            attributed,
        )

        # /user off is local and stops attribution for new turns only.
        mark = len(s.text)
        s.send("/user off\r")
        end = monotonic() + 5
        while "unattributed" not in s.text[mark:].lower() and monotonic() < end:
            s.read(.025)
        assert "unattributed" in s.text[mark:].lower(), s.text[mark:][-900:]
        settle(s)
        assert len(s.requests) == 2, s.requests

        body = turn(s, THIRD, REPLIES[2], 3)
        unattributed = rows_mentioning(body, THIRD)
        assert unattributed, ("final prompt not rendered", body[-1200:])
        assert all(AUTHOR not in row for row in unattributed), (
            "/user off turn still showed attribution on its rendered row",
            unattributed,
        )

        # Earlier attribution stays in history; current user turns are plain.
        request = s.requests[-1]
        user_messages = [m for m in request["messages"] if m["role"] == "user"]
        assert user_messages == [
            {"role": "user", "content": FIRST},
            {"role": "user", "content": SECOND},
            {"role": "user", "content": THIRD},
        ], request["messages"]

        assert s.quit() == 0, s.text[-900:]
        assert len(s.requests) == 3, s.requests


if __name__ == "__main__":
    main()
    print("OK: /user attributes new turns on screen and /user off clears later turns")
