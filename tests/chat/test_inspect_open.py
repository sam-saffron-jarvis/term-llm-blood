#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_open.py ./term-llm."""

import time

from chat_driver import Chat

MODEL = 'fixture'
QUESTION = 'first question alpha'
REPLY = 'first reply beta'
NEXT = 'second question gamma'
NEXT_REPLY = 'second reply delta'
TURNS = [[REPLY], [NEXT_REPLY]]


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.025)
    assert len(s.requests) == count, ('wrong request count', count, len(s.requests))
    return s.requests[count - 1]


def wait_output(s, start, text, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if text in s.text[start:]:
            return
        s.read(.025)
    raise AssertionError((text, s.text[start:][-1200:]))


def settle(s, seconds=.25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


def last_user(body):
    messages = body.get('messages') or []
    assert messages and messages[-1].get('role') == 'user', messages[-2:]
    return messages[-1].get('content')


def opens_inspector(s, trigger):
    start = len(s.text)
    s.send(trigger)
    wait_output(s, start, 'Conversation Inspector')
    wait_output(s, start, 'Model Information')
    wait_output(s, start, '╭─ System')
    wait_output(s, start, '╭─ User')
    wait_output(s, start, '╭─ Assistant')
    wait_output(s, start, MODEL)
    wait_output(s, start, QUESTION)
    wait_output(s, start, REPLY)
    assert len(s.requests) == 1, ('opening inspector sent a request', len(s.requests))


def closes_inspector(s, key):
    start = len(s.text)
    s.send(key)
    wait_output(s, start, 'Type a message')
    assert len(s.requests) == 1, ('closing inspector sent a request', len(s.requests))
    settle(s, .15)


with Chat(turns=TURNS, start=.08, gap=.06, cols=80, rows=24) as s:
    s.send(QUESTION)
    s.send('\r')
    first = wait_requests(s, 1)
    assert last_user(first) == QUESTION, first.get('messages')[-2:]
    assert MODEL in (first.get('model') or ''), first.get('model')
    s.expect(REPLY, timeout=5)
    settle(s)
    assert len(s.requests) == 1, s.requests

    # Ctrl+O opens the inspector showing the model and the first exchange.
    opens_inspector(s, b'\x0f')

    # q closes it without sending a request or leaking into the draft.
    closes_inspector(s, 'q')

    # /inspect opens the same view; Esc closes it.
    opens_inspector(s, '/inspect\r')
    closes_inspector(s, b'\x1b')

    # The next message still uses the same model and full prior context.
    s.send(NEXT)
    s.send('\r')
    second = wait_requests(s, 2)
    assert len(s.requests) == 2, s.requests
    assert last_user(second) == NEXT, second.get('messages')[-2:]
    assert second.get('model') == first.get('model'), second.get('model')
    contents = [m.get('content') for m in (second.get('messages') or [])]
    assert QUESTION in contents, ('first question missing from history', contents)
    assert REPLY in contents, ('first reply missing from history', contents)
    s.expect(NEXT_REPLY, timeout=5)
    settle(s)
    assert len(s.requests) == 2, s.requests

    s.quit()
    assert s.finish() == 0, 'chat did not exit cleanly'

print('OK: Ctrl+O/q and /inspect/Esc inspect model and first exchange without HTTP, then chat continues')
