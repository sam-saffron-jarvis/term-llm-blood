#!/usr/bin/env python3
"""Exercise SSE framing: python3 -B tests/exec/test_info_multiline.py ./term-llm."""

from info_viewer_driver import Info


# Each packet need not correspond to an event. Repeated data fields form one
# JSON payload; an empty data field is not the blank line that dispatches it.
packets = [
    b': opening heartbeat\r\n\r\n',
    b'id: 1\r\nevent: message\r\ndata: {"choices": [\r\n',
    b': in-event heartbeat\r\ndata:\r\n'
    b'data:{"delta":{"content":"First fragment"}}\r\n'
    b'data: ]}\r\n',
    b'\r\n\r\n: between events\n\n'
    b'data: {"choices":[{"delta":{"content":" and second fragment."}}]}\n\n',
    b'data: [DONE]\n\n',
]

with Info(raw=packets, split=7) as s:
    s.open()
    s.expect('First fragment and second fragment.')
    s.expect('q/Esc/Enter to exit')
    for marker in ('opening heartbeat', 'in-event heartbeat', 'between events'):
        assert marker not in s.text, s.text
    s.leave()
    s.send('q')
    assert s.finish() == 0, s.text

print('OK: exec info joins multiline SSE data and ignores comments and empty events')
