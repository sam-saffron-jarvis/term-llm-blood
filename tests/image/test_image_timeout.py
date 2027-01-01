#!/usr/bin/env python3
"""Check the image request budget: python3 -B tests/image/test_image_timeout.py ./term-llm."""

from time import monotonic

from image_driver import Image, PNG


PROMPT = 'A blue square on a white background'
BUDGET = '300ms'

# A fast reply is usable with the very same budget and raw output mode.
with Image() as h:
    result = h.run(PROMPT, '--timeout', BUDGET, '-o', '-')
    assert result.returncode == 0, result.stderr
    assert result.stdout == PNG, result.stdout
    assert len(h.posts) == 1, len(h.posts)

# The fixture receives the POST, then stalls. Cancellation must not replay it,
# write image bytes to stdout, create the requested file, or claim success.
for output in ('-', 'timed-out.png'):
    with Image() as h:
        h.delay = 1
        started = monotonic()
        result = h.run(PROMPT, '--timeout', BUDGET, '-o', output)
        elapsed = monotonic() - started
        assert result.returncode > 0, (result.returncode, result.stderr)
        assert len(h.posts) == 1, len(h.posts)
        assert 0.20 <= elapsed < h.delay, (elapsed, result.stderr)
        diagnostic = result.stderr.lower()
        assert any(term in diagnostic for term in (b'timeout', b'timed out', b'deadline')), result.stderr
        assert result.stdout == b'', result.stdout
        assert b'saved to:' not in diagnostic, result.stderr
        if output != '-':
            assert not (h.root / output).exists(), output

# Invalid durations must fail before contacting even the discovery endpoint.
for budget in ('not-a-duration', '0s', '-1s', '24h1s'):
    with Image() as h:
        result = h.run(PROMPT, '--timeout=' + budget, '-o', '-')
        assert result.returncode > 0, (budget, result.returncode, result.stderr)
        assert not h.gets and not h.posts, (budget, h.gets, len(h.posts))
        assert result.stdout == b'', result.stdout
        diagnostic = result.stderr.lower()
        assert any(term in diagnostic for term in (b'timeout', b'duration', b'budget')), result.stderr

print('OK: image enforces the POST deadline without retry or output and rejects invalid budgets')
