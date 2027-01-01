#!/usr/bin/env python3
"""Check help HTTP error handling: python3 -B tests/exec/test_info_http.py ./term-llm."""

from info_viewer_driver import Info


# A well-formed stream is still an error if the HTTP status is not successful.
CASES = (
    (500, 'fixture-secret-500',
     b'data: {"choices":[{"index":0,"delta":{"content":"fixture-secret-500"}}]}\n\n'
     b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
     b'data: [DONE]\n\n'),
    (404, 'fixture-secret-404', b'<html><p>fixture-secret-404</p></html>'),
)


for status, secret, body in CASES:
    with Info(status=status, framing='length', raw=[body]) as s:
        s.open()
        s.expect(f'HTTP {status}')
        s.leave()  # First q must return to the selector, not quit exec.
        s.send('q')
        assert s.finish() == 0, s.text
        assert secret not in s.text, s.text

print('OK: help reports HTTP 500/404 without leaking the body and returns to the selector')
