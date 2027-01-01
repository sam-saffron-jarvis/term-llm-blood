#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_json.py ./term-llm."""

import json
from time import monotonic

from ask_driver import Ask, delta


first = 'First live JSON delta'
last_marker = 'Last live JSON delta'
last = f'\n{last_marker}: "雪" \\ path\n'
usage = {'choices': [], 'usage': {'prompt_tokens': 17, 'completion_tokens': 6, 'total_tokens': 23,
                                  'prompt_tokens_details': {'cached_tokens': 5}}}
gap = 1.0

with Ask(args=['--json'], turns=[[delta(first), delta(last), usage]], gap=gap) as s:
    s.expect(first)
    first_seen = monotonic()
    assert last_marker not in s.text, s.text
    s.expect(last_marker)
    # Buffered output may be read in separate chunks even though it is not streamed.
    assert monotonic() - first_seen >= gap / 4, 'JSON deltas were delivered together'
    assert s.finish() == 0, (s.stdout, s.stderr)

    assert s.requests[0]['stream_options'] == {'include_usage':True}, s.requests
    assert s.stdout.endswith(b'\n'), s.stdout
    events = [json.loads(line) for line in s.stdout.splitlines()]
    assert [event['type'] for event in events] == [
        'session.started', 'text.delta', 'text.delta', 'usage', 'stats', 'done',
    ], events
    assert [event['seq'] for event in events] == list(range(len(events))), events
    assert ''.join(event['text'] for event in events[1:3]) == first + last, events
    measured, stats, done = events[-3:]
    assert (measured['input_tokens'], measured['output_tokens'], measured['cached_input_tokens']) == (12, 6, 5), measured
    assert (stats['input_tokens'], stats['output_tokens'], stats['cached_input_tokens']) == (12, 6, 5), stats
    assert stats['tool_calls'] == stats['tool_ms'] == stats['cache_write_tokens'] == 0, stats
    assert stats['llm_ms'] > 0, stats
    assert done['tokens'] == stats['output_tokens'], done

print('OK: ask --json streams ordered JSONL deltas, stats and done')
