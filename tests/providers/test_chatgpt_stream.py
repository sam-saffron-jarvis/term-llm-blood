#!/usr/bin/env python3
"""Run with python3 -B tests/providers/test_chatgpt_stream.py ./term-llm."""

from selectors import DefaultSelector, EVENT_READ
import subprocess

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

    # Pinned Go's StreamPlainText buffers deltas until Done, then publishes
    # the text once with the final spacer. No speculative text reaches pipes.
    with subprocess.Popen(
        [g.binary, 'ask', 'Stream a short reply.'],
        cwd=g.root, env=g.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as p:
        try:
            with DefaultSelector() as selector:
                selector.register(p.stdout, EVENT_READ)
                assert not selector.select(GAP / 2), 'stdout advanced before completion'
            stdout, stderr = p.communicate(timeout=12)
        finally:
            if p.poll() is None:
                p.kill()

        assert p.returncode == 0, (p.returncode, stderr)
        assert stdout == EXPECTED + b'\n\n', ('expected one copy on stdout', stdout)
        assert len(g.requests) == 1 and g.requests[0].get('stream') is True, g.requests

print('OK: ChatGPT ask commits streamed text to pipes once, at completion')
