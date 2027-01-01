#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_ranges.py ./term-llm."""

from ask_driver import Ask


# Distinct markers expose off-by-one errors as well as whole-file leakage.
closed = 'closed-before\nclosed-start: café\n\nclosed-end\nclosed-after'
head = 'head-first\nhead-end\nhead-after'
tail = 'tail-before\ntail-start\ntail-last'
with Ask(
    args=['-f', 'report 09:30.log:2-4', '-f', 'head.txt:-2', '-f', 'tail.txt:2-'],
    files={'report 09:30.log': closed, 'head.txt': head, 'tail.txt': tail},
) as s:
    rc = s.finish()
    assert rc == 0, (rc, s.stderr)
    assert len(s.requests) == 1, s.requests
    messages = s.requests[0]['messages']
    user_content = '\n'.join(m['content'] for m in messages if m['role'] == 'user')
    for excerpt in ('closed-start: café\n\nclosed-end', 'head-first\nhead-end', 'tail-start\ntail-last'):
        assert excerpt in user_content, (excerpt, user_content)
    for marker in ('closed-before', 'closed-after', 'head-after', 'tail-before'):
        assert all(marker not in m['content'] for m in messages), (marker, messages)

# Numeric overflow is an invalid range, not a literal path fallback. Create
# both possible paths so a missing file cannot mask incorrect parsing.
for bounds in ('18446744073709551616-', '-18446744073709551616'):
    spec = f'latency.txt:{bounds}'
    with Ask(args=['-f', spec], files={'latency.txt': 'base file', spec: 'literal fallback'}) as s:
        rc = s.finish()
        assert rc != 0, (spec, s.stdout)
        assert s.stderr.strip(), (spec, rc)
        assert not s.requests, (spec, s.requests)

print('OK: ask sends only the selected literal file lines and rejects overflowing ranges locally')
