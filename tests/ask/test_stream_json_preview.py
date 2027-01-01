#!/usr/bin/env python3
"""Ask JSON uses Go's tool-specific previews rather than dumping arguments."""

import json

from ask_driver import Ask, tool


usage = {'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 4}}
with Ask(args=['--json', '--tools', 'grep', '--yolo'], files={'latency.csv': 'Tokyo,113'}, turns=[
    ['Checking. ', tool(id='grep_latency', name='grep', arguments='{"pattern":"Tokyo","path":"latency.csv"}'), usage],
    ['Done.'],
]) as s:
    assert s.finish() == 0, (s.stdout, s.stderr)
    events = [json.loads(line) for line in s.stdout.splitlines()]
    assert [row['type'] for row in events] == [
        'session.started', 'text.delta', 'tool.started', 'usage', 'tool.completed',
        'text.delta', 'stats', 'done',
    ], events
    assert events[0]['yolo'] is True, events[0]
    assert events[2]['info'] == events[4]['info'] == '(/Tokyo/ in latency.csv)', events
    assert 'Tokyo,113' not in s.stdout.decode(), s.stdout
