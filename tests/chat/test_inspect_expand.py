#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_expand.py ./term-llm."""

import time

from chat_driver import Chat

CTRL_O = '\x0f'
CTRL_E = '\x05'
HEADMARK = 'HEADMARK-W31 opening detail'
TAILMARK = 'TAILMARK-W31'
DRAFT = 'keep W31 draft'
QUESTION = 'show the long answer'
LONG_LINES = [
    HEADMARK if i == 0 else (TAILMARK if i == 79 else f'LINE-{i:03d} synthetic body row')
    for i in range(80)
]
LONG_RESPONSE = '\n'.join(LONG_LINES)
TURNS = [[LONG_RESPONSE]]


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


def settle(s, seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


with Chat(args=(), turns=TURNS, start=.08, gap=.06, cols=80, rows=24,
          env=None, config_suffix='') as s:
    start = len(s.text)
    s.send(QUESTION)
    s.send('\r')
    request = wait_requests(s, 1)
    assert request['messages'][-1]['content'] == QUESTION, request['messages'][-1]
    wait_output(s, start, TAILMARK)
    settle(s, .25)

    before_draft = len(s.text)
    s.send(DRAFT)
    wait_output(s, before_draft, DRAFT)
    settle(s, .2)

    # Ctrl+O opens the inspector at the top of the long response.
    open_start = len(s.text)
    s.send(CTRL_O)
    wait_output(s, open_start, HEADMARK)
    assert TAILMARK not in s.text[open_start:], 'inspector opened at the tail'
    settle(s, .25)

    # Ctrl+E expands the long response without jumping to its end.
    expand_start = len(s.text)
    s.send(CTRL_E)
    settle(s, .3)
    assert TAILMARK not in s.text[expand_start:], 'expand jumped to the tail'

    # G moves to the bottom, revealing the marker near the end.
    tail_start = len(s.text)
    s.send('G')
    wait_output(s, tail_start, TAILMARK)
    assert HEADMARK not in s.text[tail_start:], 'G did not leave the top of the response'
    assert len(s.requests) == 1, 'inspector navigation sent a request'
    settle(s, .25)

    # q closes the inspector back to chat with the draft untouched.
    close_start = len(s.text)
    s.send('q')
    wait_output(s, close_start, DRAFT)
    assert DRAFT + 'q' not in s.text[close_start:], 'close leaked q into the draft'
    assert len(s.requests) == 1, 'closing the inspector sent a request'
