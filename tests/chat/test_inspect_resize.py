#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_resize.py ./term-llm."""

import time

from chat_driver import Chat

QUESTION = 'show the inspector while a draft is pending'
REPLY = 'INSPECT-REPLY history token for the panel'
FINAL = 'INSPECT-CLOSE-OK draft accepted'
DRAFT = 'keep w25 draft'
CTRL_O = '\x0f'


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


def wait_change(s, start, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if len(s.text) > start:
            return
        s.read(.025)
    raise AssertionError(('no repaint after resize', s.text[start:][-900:]))


def settle(s, seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


def last_user(body):
    messages = body.get('messages') or []
    assert messages and messages[-1].get('role') == 'user', messages[-2:]
    return messages[-1].get('content')


with Chat(args=(), turns=[[REPLY], [FINAL]], start=.08, gap=.06,
          cols=80, rows=24) as s:
    s.send(QUESTION + '\r')
    assert last_user(wait_requests(s, 1)) == QUESTION, 'question changed on the wire'
    s.expect('INSPECT-REPLY', timeout=5)
    settle(s)

    # Pending draft while the inspector opens over the chat.
    before = len(s.text)
    s.send(DRAFT)
    wait_output(s, before, DRAFT)
    assert len(s.requests) == 1

    before = len(s.text)
    s.send(CTRL_O)
    wait_output(s, before, 'Inspector')
    assert len(s.requests) == 1, 'opening the inspector sent a request'

    # Shrinking to a tiny terminal must repaint the panel without crashing.
    tiny = len(s.text)
    s.resize(28, 7)
    wait_change(s, tiny)
    settle(s, .3)
    assert s.code is None, ('chat exited on tiny resize', s.text[-900:])
    assert 'panic' not in s.text[tiny:].lower(), s.text[tiny:][-900:]
    assert len(s.requests) == 1, 'tiny resize sent a request'

    # Growing back restores the inspector heading.
    back = len(s.text)
    s.resize(80, 24)
    wait_output(s, back, 'Inspector')
    assert s.code is None, ('chat exited while resizing back', s.text[-900:])
    assert 'panic' not in s.text[back:].lower(), s.text[back:][-900:]
    assert len(s.requests) == 1, 'growing back sent a request'

    # q closes the panel normally and returns to the preserved draft.
    closing = len(s.text)
    s.send('q')
    wait_output(s, closing, DRAFT)
    settle(s, .2)
    assert s.code is None, ('closing the inspector exited chat', s.text[-900:])
    s.send('\r')
    body = wait_requests(s, 2)
    assert last_user(body) == DRAFT, ('draft was not preserved through the inspector', body.get('messages', [])[-3:])
    s.expect('INSPECT-CLOSE-OK', timeout=5)
    settle(s)
    assert len(s.requests) == 2

    assert s.quit() == 0, 'chat did not exit cleanly'

print('OK: inspector survives tiny resize and back, preserves draft, closes normally')
