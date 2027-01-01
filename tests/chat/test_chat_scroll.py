#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_scroll.py ./term-llm."""

import time

from chat_driver import Chat

PAGE_UP = '\x1b[5~'
PAGE_DOWN = '\x1b[6~'
WIDE_LINE = 'The wide paragraph stays readable after the terminal grows again.'
DRAFT = 'keep W29 draft'
QUESTIONS = [f'question {i} about scrolling' for i in range(1, 7)]
TURNS = [
    ['\n\n'.join([f'HIST-{i:02d} row {j} keeps enough words on screen for paging checks'
                  for j in range(1, 7)] + [WIDE_LINE])]
    for i in range(1, len(QUESTIONS) + 1)
] + [['WIRE-OK draft accepted']]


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


def page(s, key, count=20):
    for _ in range(count):
        s.send(key)
        s.read(.02)
    s.read(.1)


def last_user(body):
    messages = body.get('messages') or []
    assert messages and messages[-1].get('role') == 'user', messages[-2:]
    return messages[-1].get('content')


with Chat(args=(), turns=TURNS, start=.08, gap=.06, cols=80, rows=24,
          env=None, config_suffix='') as s:
    for i, question in enumerate(QUESTIONS, 1):
        s.send(question)
        s.send('\r')
        assert last_user(wait_requests(s, i)) == question, 'question changed on the wire'
        s.expect(f'HIST-{i:02d} row 6', timeout=5)
        settle(s, .2)
    assert len(s.requests) == len(QUESTIONS)

    # Type a draft, then leave the bottom of the history.
    before_draft = len(s.text)
    s.send(DRAFT)
    wait_output(s, before_draft, DRAFT)
    assert 'HIST-01' not in s.text[before_draft:], 'old history should be off screen at the bottom'

    start = len(s.text)
    page(s, PAGE_UP)
    wait_output(s, start, 'HIST-01')
    assert len(s.requests) == len(QUESTIONS), 'paging up sent a request'

    start = len(s.text)
    page(s, PAGE_DOWN)
    wait_output(s, start, 'HIST-06 row 6')
    assert len(s.requests) == len(QUESTIONS), 'paging down sent a request'
    settle(s)

    # A narrow resize must reflow the history and keep the composer draft.
    start = len(s.text)
    s.resize(40, 18)
    wait_output(s, start, DRAFT)
    wait_output(s, start, 'wide paragraph stays')
    assert WIDE_LINE not in s.text[start:], 'conversation did not reflow at the narrower width'
    assert len(s.requests) == len(QUESTIONS), 'narrow resize sent a request'

    # Growing the terminal restores the single wide row and the same draft.
    start = len(s.text)
    s.resize(80, 24)
    wait_output(s, start, WIDE_LINE)
    wait_output(s, start, DRAFT)
    assert len(s.requests) == len(QUESTIONS), 'wide resize sent a request'

    # Submitting the recovered draft must send the exact text with full context.
    s.send('\r')
    body = wait_requests(s, len(QUESTIONS) + 1)
    assert last_user(body) == DRAFT, ('draft was not recovered on the wire', body.get('messages', [])[-3:])
    contents = [m.get('content') for m in (body.get('messages') or [])]
    assert QUESTIONS[0] in contents, 'long conversation lost its first question'
    assert any(isinstance(c, str) and 'HIST-01 row 1' in c for c in contents), 'long conversation lost earlier replies'
    s.expect('WIRE-OK', timeout=5)
    settle(s)
    assert len(s.requests) == len(QUESTIONS) + 1

    s.quit()
    assert s.finish() == 0, 'chat did not exit cleanly'

print('OK: long chat pages, reflows on resize, recovers its draft and sends it once')
