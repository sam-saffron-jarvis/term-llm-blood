#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_inspect_system.py ./term-llm."""

import time

from chat_driver import Chat

PASTE_START = '\x1b[200~'
PASTE_END = '\x1b[201~'
HEADMARK = 'SYSMARK-W28 opening custom system prompt'
TAILMARK = 'SYSEND-W28'
PROMPT_LINES = [
    HEADMARK if i == 0 else (TAILMARK if i == 179 else f'W28 filler system line {i:02d}')
    for i in range(180)
]
PROMPT = '\n'.join(PROMPT_LINES)
# Pinned Go ExecuteCommand splits on Fields; cmdSystem rejoins with spaces.
FOLDED_PROMPT = ' '.join(PROMPT.split())
QUESTION = 'after inspect W28'
REPLY = 'W28 reply after custom system prompt'


def paste(text):
    return PASTE_START + text + PASTE_END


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
            return s.text[start:]
        s.read(.025)
    raise AssertionError((text, s.text[start:][-1200:]))


def settle(s, seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.025)


with Chat(turns=[[REPLY]], start=.08, gap=.06, cols=80, rows=24) as s:
    # /system accepts a pasted custom multiline prompt without contacting the model.
    s.send(paste('/system ' + PROMPT))
    s.send('\r')
    wait_output(s, 0, 'System prompt set for this session')
    assert len(s.requests) == 0, ('/system used transport', s.requests)
    s.send('q')
    settle(s, .1)

    # /inspect opens the Inspector and previews the start of the custom prompt.
    opened = len(s.text)
    s.send('/inspect\r')
    wait_output(s, opened, 'Inspector')
    wait_output(s, opened, 'System Prompt')
    wait_output(s, opened, HEADMARK)
    settle(s, .25)
    panel = s.text[opened:]
    assert TAILMARK not in panel, ('preview already showed full prompt', panel[-900:])
    assert 'expand' in panel.lower(), ('no expand affordance in collapsed inspector', panel[-900:])
    assert len(s.requests) == 0, ('/inspect used transport', s.requests)

    # e expands the prompt; the tail becomes reachable at the bottom.
    expanded = len(s.text)
    s.send('e')
    settle(s, .25)
    s.send('G')
    wait_output(s, expanded, TAILMARK)
    settle(s, .2)
    expanded_text = s.text[expanded:]
    assert HEADMARK not in expanded_text, ('G left the top visible', expanded_text[-900:])
    assert len(s.requests) == 0, ('expanding prompt used transport', s.requests)

    # e again collapses back to the preview and the tail disappears.
    collapsed = len(s.text)
    s.send('e')
    wait_output(s, collapsed, 'expand')
    settle(s, .25)
    collapsed_text = s.text[collapsed:]
    assert TAILMARK not in collapsed_text, ('collapse kept full prompt', collapsed_text[-900:])
    s.send('g')
    wait_output(s, collapsed, HEADMARK)
    assert len(s.requests) == 0, ('collapsing prompt used transport', s.requests)

    # q closes the inspector without sending anything.
    s.send('q')
    settle(s, .25)
    assert len(s.requests) == 0, ('closing inspector used transport', s.requests)

    # The next real message carries the exact whitespace-folded custom system prompt.
    s.send(QUESTION + '\r')
    request = wait_requests(s, 1)
    messages = request['messages']
    assert messages[0] == {'role': 'system', 'content': FOLDED_PROMPT}, messages[0]
    assert messages[-1] == {'role': 'user', 'content': QUESTION}, messages[-1]
    assert all('/system' not in m['content'] for m in messages), messages
    s.expect(REPLY, timeout=5)
    s.expect_idle()
    assert s.code is None, s.code
    assert s.quit() == 0, 'chat did not exit cleanly'

print('OK: /system custom multiline prompt previews, expands with e, and sends no requests')
