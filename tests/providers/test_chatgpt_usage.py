#!/usr/bin/env python3
"""Run with python3 -B tests/providers/test_chatgpt_usage.py ./term-llm.

Synthetic ChatGPT Responses stream: a completed response carries token usage.
Verify `ask --json` reports those exact counts in the final statistics/done
records instead of zeros, duplicated totals, or swapped input/output fields.
"""

import json

from chatgpt_driver import GPT


USAGE_INPUT = 17
USAGE_OUTPUT = 6
USAGE_TOTAL = 23
ANSWER = 'USAGE-OK'

completed_events = [
    {
        'type': 'response.output_text.delta',
        'item_id': 'msg_1',
        'output_index': 0,
        'content_index': 0,
        'delta': ANSWER,
    },
    {
        'type': 'response.completed',
        'response': {
            'id': 'resp_usage',
            'status': 'completed',
            'output': [],
            'usage': {
                'input_tokens': USAGE_INPUT,
                'output_tokens': USAGE_OUTPUT,
                'total_tokens': USAGE_TOTAL,
            },
        },
    },
]

with GPT() as g:
    g.turns = [completed_events]
    result = g.run('ask', '--json', 'Report usage.')

    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert len(g.requests) == 1, g.requests
    assert result.stdout.endswith(b'\n'), result.stdout
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    types = [event['type'] for event in events]
    assert types[0] == 'session.started', events
    assert types[-2:] == ['stats', 'done'], events
    assert 'error' not in types, events
    assert [event['seq'] for event in events] == list(range(len(events))), events
    assert ''.join(e.get('text', '') for e in events if e['type'] == 'text.delta') == ANSWER, events

    stats, done = events[-2:]
    assert stats['input_tokens'] == USAGE_INPUT, stats
    assert stats['output_tokens'] == USAGE_OUTPUT, stats
    assert stats['llm_calls'] == 1, stats
    assert stats['tool_calls'] == 0, stats
    assert done['tokens'] == USAGE_OUTPUT, done

print('OK: ChatGPT completed response usage maps into ask --json statistics tokens')
