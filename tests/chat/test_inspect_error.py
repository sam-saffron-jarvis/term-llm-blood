#!/usr/bin/env python3
"""A failed turn remains inspectable without poisoning the next chat request:
python3 -B tests/chat/test_inspect_error.py ./term-llm."""

import json
import time

from chat_driver import Chat


PROMPT = 'First question'
NEXT = 'Second question'
CANARY = 'BLOOD-INSPECT-CANARY'
ERROR = 'malformed ask stream event'
TURNS = [
    # Truncated JSON containing a distinctive error marker: the stream fails.
    [b'data: {"error":"' + CANARY.encode() + b'",\n\n'],
    ['Ready.'],
]


def wait_requests(s, count, timeout=5):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) >= count, (len(s.requests), s.requests, s.text[-600:])
    assert len(s.requests) == count, ('unexpected retry', len(s.requests), s.requests)


def wait_error(s, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s.read(.02)
        low = s.text.lower()
        if any(word in low for word in ('malformed', 'error', 'fail', 'invalid')):
            return
    raise AssertionError(('missing error feedback', s.text[-900:]))


def check():
    with Chat(args=(), turns=TURNS, start=.08, gap=.06,
              cols=80, rows=24, env=None, config_suffix='') as s:
        # First turn fails while streaming. Wait for the request, then the
        # error, rather than treating the echoed prompt as a response.
        s.send(PROMPT + '\r')
        wait_requests(s, 1)
        wait_error(s)
        assert ERROR in s.text, s.text[-900:]

        # A failed turn must not trigger an automatic retry.
        end = time.monotonic() + .5
        while time.monotonic() < end:
            s.read(.03)
        assert len(s.requests) == 1, ('failed turn retried', s.requests)
        assert CANARY not in s.text, s.text[-600:]

        # Open the inspector on the failed exchange. It must show the failed
        # prompt and its error detail, still without leaking the raw provider
        # payload. Resize forces a full repaint of the panel body so unchanged
        # rows cannot hide behind incremental screen updates.
        opened_at = len(s.text)
        s.send(b'\x0f')  # Ctrl+O opens the inspector.
        s.expect('Inspector', timeout=5)
        s.resize(79, 24)
        s.read(.15)
        panel = s.text[opened_at:]
        assert 'Inspector' in panel, panel[-900:]
        assert PROMPT in panel, panel[-900:]
        assert ERROR in panel, panel[-900:]
        assert CANARY not in s.text, ('raw provider error shown', s.text[-600:])
        assert len(s.requests) == 1, ('inspect retried failed turn', s.requests)

        # Closing the inspector preserves the conversation. The next request
        # is a fresh turn and must exclude the failed exchange entirely.
        s.send('q')
        s.read(.1)
        s.send(NEXT + '\r')
        wait_requests(s, 2)
        s.expect('Ready.', timeout=5)
        # Pinned Go does not execute /quit from the streaming slash handler.
        s.expect_idle()
        assert len(s.requests) == 2, ('unexpected extra request', s.requests)

        code = s.quit()
        if code is None:
            code = s.finish(timeout=5)
        assert code == 0, (code, s.text[-600:])

    first, second = s.requests
    first_users = [m.get('content') for m in first.get('messages', [])
                   if m.get('role') == 'user']
    assert first_users == [PROMPT], first_users

    second_messages = second.get('messages', [])
    second_users = [m for m in second_messages if m.get('role') == 'user']
    assert [m.get('content') for m in second_users] == [NEXT], second_users
    for message in second_messages:
        assert message.get('role') in ('system', 'user'), ('failure replayed', message)
        content = message.get('content') or ''
        assert PROMPT not in content, ('failed prompt replayed', message)
        assert ERROR not in content, ('failed error replayed', message)
        assert CANARY not in content, message


if __name__ == '__main__':
    check()
    print('OK: failed turn is inspectable and excluded from the next chat request')
