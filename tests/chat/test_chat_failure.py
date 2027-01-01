#!/usr/bin/env python3
"""Chat survives a malformed stream without retrying or poisoning history:
python3 -B tests/chat/test_chat_failure.py ./term-llm."""

import json
import time

from chat_driver import Chat


PROMPT = 'First question'
NEXT = 'Second question'
CANARY = 'BLOOD-ERROR-CANARY'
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
        # First turn fails while streaming. Wait for the request, then the error,
        # rather than treating the echoed prompt as a response.
        s.send(PROMPT + '\r')
        wait_requests(s, 1)
        wait_error(s)

        # A failed turn must not trigger an automatic retry.
        end = time.monotonic() + .5
        while time.monotonic() < end:
            s.read(.03)
        assert len(s.requests) == 1, ('failed turn retried', s.requests)
        assert CANARY not in s.text, s.text[-600:]

        # The next turn succeeds normally.
        s.send(NEXT + '\r')
        wait_requests(s, 2)
        s.expect('Ready.', timeout=5)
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
    assert second_users, second
    assert second_users[-1].get('content') == NEXT, second_users
    for message in second_users:
        content = message.get('content') or ''
        assert content in (PROMPT, NEXT), ('error content sent as user', message)
        assert CANARY not in content, message

    # No error or malformed-stream text may leak into the model's replay.
    replay = json.dumps(second_messages, ensure_ascii=False)
    assert CANARY not in replay, second
    assert 'malformed ask stream event' not in replay, second


if __name__ == '__main__':
    check()
    print('OK: malformed chat stream is reported once and the next request succeeds cleanly')
