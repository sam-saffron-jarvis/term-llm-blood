#!/usr/bin/env python3
"""Cancel command help midstream: python3 -B tests/exec/test_info_mid.py ./term-llm."""

from info_viewer_driver import Info, ITEMS


markers = [f'info-mid-suggestion-{i}' for i in range(len(ITEMS))]
items = [dict(item, command=f'printf test > {marker}')
         for item, marker in zip(ITEMS, markers)]
example_marker = 'info-mid-example'
first = f'Partial advisory help\n\n```sh\nprintf test > {example_marker}\n```\n'
tail = 'Undelivered final advisory text'

# The tail (and completion) cannot arrive within the wait for the first
# chunk plus the wait for the selector to return.
with Info(items=items, parts=[first, '\n' + tail], gap=12, framing='chunked') as s:
    s.open(index=1)
    s.expect('Partial advisory help')
    s.leave(key='q')
    s.send('q')
    assert s.finish() == 0, s.text
    assert tail not in s.text, s.text
    assert len(s.requests) == 2, s.requests
    assert s.stdout == b'', s.stdout
    for marker in [*markers, example_marker]:
        assert not (s.root / marker).exists(), (marker, s.text)

print('OK: canceled partial help and returned to the selector without executing')
