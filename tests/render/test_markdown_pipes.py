#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_pipes.py ./term-llm."""

import json

from ask_driver import Ask


# Split inside an entity, a URL escape, and a table cell so the streamed
# output must preserve the Markdown even before those constructs are complete.
CHUNKS = [
    '## Signal &cop',
    'y; and &#x2192;  \n[plot](https://example.invalid/trace\\',
    '(latest\\)?a=1&amp;b=2 "raw link")\n\n'
    '| Metric | Observation |\n'
    '| :--- | ---: |\n'
    '| `p95` | 東京 &amp; a value too wide for ',
    'twenty columns |\n'
    '| escaped \\| bar | **steady** |',
]
SOURCE = ''.join(CHUNKS)


def check(args):
    # COLUMNS constrains any renderer that consults it even without a TTY.
    with Ask(args=args, turns=[CHUNKS], tty=False, env={'COLUMNS': '20'}, gap=0) as session:
        assert session.finish() == 0, (args, session.stdout, session.stderr)
        assert session.stderr == b'', (args, session.stderr)
        assert len(session.requests) == 1 and session.requests[0].get('stream') is True, session.requests
        if args == ('--json',):
            assert session.stdout.endswith(b'\n'), session.stdout
            events = [json.loads(line) for line in session.stdout.splitlines()]
            assert events[0]['type'] == 'session.started', events
            assert events[-1]['type'] == 'done', events
            text = ''.join(event['text'] for event in events if event['type'] == 'text.delta')
            assert text == SOURCE, (text, SOURCE)
        else:
            expected = (SOURCE + '\n\n').encode('utf-8')
            assert session.stdout == expected, (args, session.stdout, expected)


if __name__ == '__main__':
    for flags in ((), ('--porcelain',), ('--text',), ('--json',)):
        check(flags)
    print('OK: non-TTY output preserves escaped links, entities, and table Markdown')
