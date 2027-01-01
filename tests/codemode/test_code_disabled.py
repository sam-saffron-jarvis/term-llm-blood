#!/usr/bin/env python3
"""Without --tools a forced spawn_script request must fail closed:
python3 -B tests/codemode/test_code_disabled.py ./term-llm."""

import json
import time

from ask_driver import tool
from chat_driver import Chat


PROMPT = 'Use the code tool'
NEXT = 'Explain the failure'
MARKER = 'BLOOD-CODE-RAN'
TURNS = [
    # The fixture forces a tool call even though no tools were offered.
    [tool(id='forced_disabled', name='spawn_script', index=0,
          arguments=json.dumps({'code': f'return "{MARKER}"'}))],
    ['Tools stay off.'],
]


def wait_requests(s, count, timeout=5):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) >= count, (len(s.requests), s.requests, s.text[-600:])
    assert len(s.requests) == count, ('unexpected follow-up request', len(s.requests), s.requests)


def drain(s, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s.read(.03)


def check():
    with Chat(args=("--no-search",), turns=TURNS) as s:
        s.send(PROMPT + '\r')
        wait_requests(s, 1)

        # The forced tool call fails the turn visibly instead of replying.
        s.expect('Tools are disabled', timeout=5)
        drain(s, .5)
        assert len(s.requests) == 1, ('speculative follow-up', s.requests)
        assert MARKER not in s.text, ('code output leaked', s.text[-600:])
        assert MARKER not in json.dumps(s.requests, ensure_ascii=False), s.requests

        first = s.requests[0]
        assert 'tools' not in first, first
        assert [m['role'] for m in first['messages']] == ['system', 'user'], first['messages']
        assert 'tool' not in [m['role'] for m in first['messages']], first['messages']

        # The failed tool turn is not replayed as conversation history.
        s.send(NEXT + '\r')
        wait_requests(s, 2)
        s.expect('Tools stay off.', timeout=5)
        drain(s, .4)
        assert len(s.requests) == 2, ('unexpected extra request', s.requests)
        assert s.quit() == 0, s.text

    replay = s.requests[1]
    assert 'tools' not in replay, replay
    assert [m['role'] for m in replay['messages']] == ['system', 'user'], replay['messages']
    assert replay['messages'][-1]['content'] == NEXT, replay['messages']
    encoded = json.dumps(replay, ensure_ascii=False)
    assert MARKER not in encoded and PROMPT not in encoded, replay


if __name__ == '__main__':
    check()
    print('OK: forced tool request fails closed with no code run and no follow-up')
