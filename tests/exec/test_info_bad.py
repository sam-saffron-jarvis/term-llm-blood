#!/usr/bin/env python3
"""Bad help streams must show an error: python3 -B tests/exec/test_info_bad.py ./term-llm."""

from info_viewer_driver import Info


DELTA = b'data: {"choices":[{"index":0,"delta":{"content":"Partial answer."}}]}\n\n'
CASES = (
    # The fixture keeps HTTP open past the assertion deadline. A complete
    # invalid event should fail immediately, not at the next packet or EOF.
    ('malformed JSON in a complete SSE event', 'chunked', [b'data: {invalid}\n\n', DELTA], 8),
    ('EOF with an unfinished SSE event', 'length', [DELTA, b'data: [DONE]\n'], .12),
    ('EOF after a complete delta but no stop or DONE', 'close', [DELTA], .12),
)

for name, framing, raw, gap in CASES:
    with Info(raw=raw, framing=framing, gap=gap) as s:
        s.open()
        # Send no keys until the error is visible, so dismissal cannot mask a
        # spinner left running on an invalid response.
        try:
            s.expect('Error:', timeout=4)
        except AssertionError as exc:
            raise AssertionError(f'{name}: {exc}') from exc
        s.leave()
        s.send('q')
        assert s.finish() == 0, (name, s.text)
        assert len(s.requests) == 2, (name, s.requests)

print('OK: malformed and truncated help streams show a dismissible error')
