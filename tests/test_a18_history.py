#!/usr/bin/env python3
"""A session ID alone carries completed chat history into the next turn."""

import sys

from web_chat_fixture import Chat


with Chat(sys.argv[1]) as c:
    first = "Remember this token: violet compass."
    answer = "I will remember violet compass."
    second = "What token did I give you?"
    c.answers = [answer, "violet compass"]

    status, headers, body = c.send(first)
    assert status == 200 and b"event: response.completed" in body, (status, body)
    sid = headers.get("x-session-id")
    assert sid, headers

    status, headers, body = c.send(second, sid=sid)
    assert status == 200 and b"event: response.completed" in body, (status, body)
    assert headers.get("x-session-id") == sid, headers

    assert len(c.posts) == 2, c.posts
    history = [
        [(m["role"], m["content"]) for m in post["messages"] if m["role"] != "system"]
        for post in c.posts
    ]
    assert history == [
        [("user", first)],
        [("user", first), ("assistant", answer), ("user", second)],
    ], history

print("OK: session ID alone replays the prior user and assistant messages")
