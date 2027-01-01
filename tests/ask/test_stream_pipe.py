#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_pipe.py ./term-llm."""

from ask_driver import Ask, tool


MARKDOWN = [
    '## Latency report\n\n',
    '**Zürich**: `42 ms` (p95)  ',  # Markdown hard break: preserve the spaces.
    '\n- 東京: 37 ms\n\n',
    '```csv\nregion,p95\nZürich,42\n```',
]
EXPECTED = (''.join(MARKDOWN) + '\n\n').encode('utf-8')
FILE = 'latency.csv'
FILE_BODY = 'fixture-region,51'


def check(mode, *, tty=False, read=False):
    args = list(mode)
    turns = [MARKDOWN]
    files = {}
    if read:
        args += ['--tools', 'read_file']
        turns = [[tool(arguments='{"path":"latency.csv"}')], *turns]
        files = {FILE: FILE_BODY}
    if tty:
        # Model-supplied final LF, plus the CLI's final newline. The PTY's
        # output processing maps each LF to CRLF without changing Markdown.
        turns[-1] = [*MARKDOWN, '\n']
    with Ask(args=args, turns=turns, files=files, tty=tty, cols=20) as s:
        assert s.finish() == 0, (mode, tty, s.stdout, s.stderr)
        expected = EXPECTED.replace(b'\n', b'\r\n') if tty else EXPECTED
        if read and '--porcelain' not in mode:
            expected = b'\x1b[38;2;79;185;101m\xe2\x97\x8f\x1b[0m read_file(latency.csv)\n\n' + expected
        # Keep exact Markdown bytes while distinguishing human progress from
        # script-facing porcelain output.
        assert s.stdout == expected, (mode, tty, s.stdout, expected)
        assert s.stderr == b'', (mode, tty, s.stderr)
        assert len(s.requests) == len(turns), (mode, s.requests)
        if read:
            result = s.requests[1]['messages'][-1]
            assert result['role'] == 'tool' and f'1: {FILE_BODY}' in result['content'], result


# Go adds a plain progress row unless --porcelain suppresses it.
for flags in ((), ('--text',), ('-t',), ('--porcelain',)):
    check(flags, read=True)

# Explicit plain modes also bypass rich rendering on a real terminal.
check(('--text',), tty=True)
check(('--porcelain',), tty=True, read=True)

print('OK: redirected ask preserves exact Markdown bytes with no escapes or status; plain modes bypass TTY rendering')
