#!/usr/bin/env python3
"""Pinned Go's plain asks commit prose at tool boundaries and at done."""

from ask_driver import Ask, tool


SUCCESS = '\x1b[38;2;79;185;101m●\x1b[0m'
FAILURE = '\x1b[38;2;239;68;68m●\x1b[0m'
TURNS = [
    ['Checking.\n\n', '\n', tool(id='a', arguments='{"path":"latency.csv"}')],
    [tool(id='b', arguments='{"path":"missing.csv"}')],
    ['\n\nDone.'],
]
EXPECTED = f'Checking.\n\n{SUCCESS} read_file(latency.csv)\n{FAILURE} read_file(missing.csv)\n\nDone.\n\n'

for flags in ([], ['--text']):
    # Go's no-TTY tool markers are pre-colored, even under NO_COLOR.
    with Ask(args=[*flags, '--tools', 'read_file', '--yolo'], turns=TURNS,
             files={'latency.csv': 'Seattle,37'}, env={'NO_COLOR': '1'}) as s:
        assert s.finish() == 0, (s.stdout, s.stderr)
        assert s.stdout == EXPECTED.encode(), (s.stdout, EXPECTED)
        assert s.stderr == b'', s.stderr
        assert len(s.requests) == 3, s.requests
        assert 'Seattle,37' in s.requests[1]['messages'][-1]['content'], s.requests

with Ask(args=['--porcelain', '--tools', 'read_file', '--yolo'], turns=TURNS,
         files={'latency.csv': 'Seattle,37'}) as s:
    assert s.finish() == 0, (s.stdout, s.stderr)
    assert s.stdout == b'Checking.\n\nDone.\n\n', s.stdout
    assert s.stderr == b'', s.stderr

# An ordinary redirected ask is not an opt-in to displaying credentials in
# tool arguments. The fixture deliberately uses a synthetic token-like path.
private_path = 'token=fixture-not-a-real-secret'
with Ask(args=['--tools', 'read_file', '--yolo'], files={private_path: 'paper'}, turns=[
    [tool(arguments='{"path":"token\\u003dfixture-not-a-real-secret"}')], ['Done.'],
]) as s:
    assert s.finish() == 0, (s.stdout, s.stderr)
    assert s.stdout == f'{SUCCESS} read_file\n\nDone.\n\n'.encode(), s.stdout
    assert private_path.encode() not in s.stderr, s.stderr
    assert 'paper' in s.requests[1]['messages'][-1]['content'], s.requests
