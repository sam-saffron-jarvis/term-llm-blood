#!/usr/bin/env python3
"""Run with python3 -B tests/providers/test_chatgpt_stream.py ./term-llm."""

import os
from selectors import DefaultSelector, EVENT_READ
import subprocess
from time import monotonic

from chatgpt_driver import GPT


TEXT = 'Hello from a streamed ChatGPT delta.'
EXPECTED = TEXT.encode('utf-8')
GAP = 3.0


with GPT() as g:
    g.gap = GAP
    g.turns = [[
        {
            'type': 'response.output_text.delta',
            'item_id': 'msg_stream',
            'output_index': 0,
            'content_index': 0,
            'delta': TEXT,
        },
        {
            'type': 'response.completed',
            'response': {
                'id': 'resp_stream',
                'status': 'completed',
                'output': [{
                    'id': 'msg_stream',
                    'type': 'message',
                    'role': 'assistant',
                    'status': 'completed',
                    'content': [{'type': 'output_text', 'text': TEXT, 'annotations': []}],
                }],
            },
        },
    ]]

    # The server cannot send completion until at least GAP seconds after
    # the first event, so a deadline set before launch excludes buffered output.
    deadline = monotonic() + GAP
    with subprocess.Popen(
        [g.binary, 'ask', 'Stream a short reply.'],
        cwd=g.root, env=g.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as p:
        early = bytearray()
        try:
            with DefaultSelector() as selector:
                selector.register(p.stdout, EVENT_READ)
                while len(early) < len(EXPECTED):
                    remaining = deadline - monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        break
                    chunk = os.read(p.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    early.extend(chunk)
            assert early.startswith(EXPECTED) and monotonic() < deadline, (
                'ask did not stream its delta to stdout before response.completed', bytes(early)
            )
            rest, stderr = p.communicate(timeout=12)
        finally:
            if p.poll() is None:
                p.kill()

        assert p.returncode == 0, (p.returncode, stderr)
        stdout = bytes(early) + rest
        assert stdout == EXPECTED + b'\n', ('expected one copy on stdout', stdout)
        assert len(g.requests) == 1 and g.requests[0].get('stream') is True, g.requests

print('OK: ChatGPT ask streams to stdout before completion and prints final text only once')
