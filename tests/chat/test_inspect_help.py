#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_help.py ./term-llm."""

import time

from chat_driver import Chat

PAGE_UP = '\x1b[5~'
PAGE_DOWN = '\x1b[6~'
DOWN = '\x1b[B'
CTRL_H = b'\x08'
ESC = b'\x1b'

DRAFT = 'keep W27 draft across help'
LONG_REPLY = '\n'.join(
    f'OLD-{i:02d} conversation rows stay put while help opens' for i in range(1, 10)
)
TURNS = [
    ['Ready'],
    [LONG_REPLY],
    ['SECOND-REPLY done'],
    ['DRAFT-OK'],
    ['AFTER-OK'],
]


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
            s.read(.06)
            return s.text[start:]
        s.read(.025)
    raise AssertionError((text, s.text[start:][-1400:]))


def settle(s, seconds=.2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


def last_user(body):
    messages = body.get('messages') or []
    assert messages and messages[-1].get('role') == 'user', messages[-2:]
    return messages[-1].get('content')


def footer_line(chunk):
    lines = [line.strip() for line in chunk.splitlines() if line.strip()]
    assert lines, chunk
    return lines[-1]


with Chat(args=(), turns=TURNS, start=.08, gap=0, cols=80, rows=12) as s:
    s.send('hello\r')
    s.expect('Ready')
    s.read(.1)
    s.send('first\r')
    s.expect('OLD-09')
    s.read(.1)
    s.send('second\r')
    s.expect('SECOND-REPLY')
    s.read(.1)
    assert len(s.requests) == 3

    # Leave the bottom of the conversation, then type a draft.
    start = len(s.text)
    for _ in range(5):
        s.send(PAGE_UP)
        s.read(.02)
    wait_output(s, start, 'OLD-01')
    start = len(s.text)
    s.send(DRAFT)
    wait_output(s, start, DRAFT)

    # Ctrl+H opens a full-screen Help panel with shortcut and footer hints,
    # without sending the draft or exposing it inside the panel.
    requests_before = len(s.requests)
    start = len(s.text)
    s.send(CTRL_H)
    wait_output(s, start, 'Keyboard shortcuts')
    settle(s, .15)
    chunk = s.text[start:]
    assert 'Help' in chunk, chunk
    for hint in ('/inspect', '/transcript', 'Esc'):
        assert hint in chunk, (hint, chunk)
    foot = footer_line(chunk)
    assert 'Esc' in foot and 'scroll' in foot, foot
    assert DRAFT not in chunk, chunk
    assert len(s.requests) == requests_before

    # Paging and stepping move the help body while keeping the panel open.
    start = len(s.text)
    s.send(PAGE_DOWN)
    wait_output(s, start, 'PageUp')
    start = len(s.text)
    s.send('G')
    settle(s, .1)  # G at the last page does not need a repaint.
    start = len(s.text)
    s.send('g')
    wait_output(s, start, 'Slash commands')
    start = len(s.text)
    for _ in range(3):
        s.send(DOWN)
        s.read(.02)
    wait_output(s, start, 'Ctrl+H')
    assert len(s.requests) == requests_before

    # Keys inside the help panel never edit the hidden draft.
    s.send('zzz')
    s.read(.1)

    # Esc closes Help and restores the chat's own scroll position and draft.
    start = len(s.text)
    s.send(ESC)
    wait_output(s, start, 'OLD-01')
    settle(s, .15)
    chunk = s.text[start:]
    assert DRAFT in chunk, chunk
    assert 'Keyboard shortcuts' not in chunk, chunk
    assert len(s.requests) == requests_before

    # Submitting the recovered draft sends it exactly once, unmodified.
    s.send('\r')
    body = wait_requests(s, 4)
    assert last_user(body) == DRAFT, last_user(body)
    s.expect('DRAFT-OK')
    settle(s)

    # /help opens the same Help panel without sending a chat turn.
    s.send('/help')
    s.read(.15)
    start = len(s.text)
    s.send('\r')
    wait_output(s, start, 'Keyboard shortcuts')
    settle(s, .15)
    chunk = s.text[start:]
    assert 'Help' in chunk and 'Slash commands' in chunk, chunk
    foot = footer_line(chunk)
    assert 'Esc' in foot and 'scroll' in foot, foot
    assert len(s.requests) == 4

    start = len(s.text)
    s.send('G')
    wait_output(s, start, 'PageUp')
    start = len(s.text)
    s.send(PAGE_UP)
    wait_output(s, start, 'Slash commands')
    assert len(s.requests) == 4

    # q closes /help back at the conversation bottom and clears the command.
    start = len(s.text)
    s.send('q')
    wait_output(s, start, 'DRAFT-OK')
    settle(s, .15)
    chunk = s.text[start:]
    assert 'OLD-01' not in chunk, chunk
    assert 'Keyboard shortcuts' not in chunk, chunk
    assert len(s.requests) == 4

    start = len(s.text)
    s.send('after help\r')
    body = wait_requests(s, 5)
    assert last_user(body) == 'after help', last_user(body)
    s.expect('AFTER-OK')
    users = [
        m.get('content')
        for m in (body.get('messages') or [])
        if m.get('role') == 'user'
    ]
    assert users == ['hello', 'first', 'second', DRAFT, 'after help'], users

    s.send('/quit\r')
    assert s.finish() == 0, s.text[-1200:]
    assert len(s.requests) == 5

print('OK: Ctrl+H and /help panels scroll with hints while preserving draft and chat scroll')
