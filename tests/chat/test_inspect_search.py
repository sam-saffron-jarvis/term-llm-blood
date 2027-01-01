#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_search.py ./term-llm."""

import time

from chat_driver import Chat

PROMPTS = [f"history question {i}" for i in range(1, 13)]
NEEDLE = "needle"
FIRST_MARKER = "needle first marker alpha731"
LATER_MARKER = "needle later marker omega988"
TURNS = []
for i in range(1, len(PROMPTS) + 1):
    lines = [f"reply {i:02d} detail {j}" for j in range(1, 5)]
    if i == 1:
        lines = [FIRST_MARKER] + lines
    if i == len(PROMPTS):
        lines = lines + [LATER_MARKER]
    TURNS.append(["\n\n".join(lines)])
TURNS.append(["reply 13 detail 4"])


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


with Chat(args=(), turns=TURNS, start=.08, gap=0, cols=80, rows=24) as s:
    for i, prompt in enumerate(PROMPTS, 1):
        s.send(prompt)
        s.send('\r')
        s.expect(f'reply {i:02d} detail 4', timeout=5)
        settle(s, .04)
    s.expect(LATER_MARKER, timeout=5)
    assert len(s.requests) == len(PROMPTS)

    # The long transcript opens at the bottom, so only the latest marker is
    # visible while the first marker stays off screen above.
    start = len(s.text)
    s.send('/transcript\r')
    wait_output(s, start, 'Transcript')
    wait_output(s, start, LATER_MARKER)
    assert FIRST_MARKER not in s.text[start:], 'long transcript should open at the bottom'
    assert len(s.requests) == len(PROMPTS), '/transcript was submitted as a prompt'
    settle(s, .2)

    # Search from the panel for a marker shared by the first and last turns.
    # Enter must land on the first match without posting the query.
    start = len(s.text)
    s.send('/')
    settle(s, .1)
    s.send(NEEDLE)
    settle(s, .15)
    s.send('\r')
    wait_output(s, start, FIRST_MARKER)
    settle(s, .2)
    assert FIRST_MARKER in s.text[start:], ('search did not reveal the first marker', s.text[start:][-1200:])
    assert len(s.requests) == len(PROMPTS), 'panel search submitted a prompt'
    settle(s, .2)
    assert len(s.requests) == len(PROMPTS), 'panel search reached the model'

    # Leave the panel and confirm the next prompt is the only new turn sent.
    s.send(b'\x1b')
    settle(s, .15)
    s.send(b'\x1b')
    settle(s, .15)
    s.send('after panel')
    s.send('\r')
    body = wait_requests(s, len(PROMPTS) + 1)
    assert last_user(body) == 'after panel', body.get('messages', [])[-3:]
    assert len(s.requests) == len(PROMPTS) + 1
    users = [m.get('content') for m in (body.get('messages') or []) if m.get('role') == 'user']
    assert users == PROMPTS + ['after panel'], users
    s.expect('reply 13 detail 4', timeout=5)

    s.quit()
    assert s.finish() == 0, 'chat did not exit cleanly'
    assert len(s.requests) == len(PROMPTS) + 1

print('OK: transcript search reveals the first marker without submitting a prompt')
