#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_code.py ./term-llm."""

from ask_driver import Ask
from test_markdown_boundaries import CSI


def painted_text(raw):
    # Replay the short, unwrapped answer: Go can paint a provisional row even
    # for a single delta. Keep actual row contents, including Unicode spaces.
    rows = [[] for _ in range(24)]
    y = x = 0
    for token in CSI.finditer(raw.decode('utf-8')):
        params, intermediate, op = token.groups()
        if op:
            if op in 'mu' or params.startswith('?'):
                continue
            assert not intermediate and (not params or params.isascii() and params.isdigit()), token[0]
            n = int(params or '0')
            if op == 'A':
                y = max(0, y - (n or 1))
            elif op == 'C':
                x += n or 1
            elif op == 'K' and n in (0, 2):
                del rows[y][x if n == 0 else 0:]
            elif op == 'J' and n == 0:
                del rows[y][x:]
                rows[y + 1:] = [[] for _ in rows[y + 1:]]
            elif op == 'X':
                length = max(0, min(n or 1, len(rows[y]) - x))
                rows[y][x:x + length] = [' '] * length
            elif op == 'L':
                count = min(n or 1, len(rows) - y)
                rows[y:y] = [[] for _ in range(count)]
                del rows[-count:]
            else:
                raise AssertionError(('unhandled paint operation', token[0], raw))
        elif token[0] == '\r':
            x = 0
        elif token[0] == '\n':
            y += 1
        else:
            row = rows[y]
            row.extend([' '] * max(0, x + 1 - len(row)))
            row[x] = token[0]
            x += 1
    return '\n'.join(''.join(row) for row in rows).strip('\n')


def terminal_text(markdown):
    with Ask(turns=[[markdown]], tty=True, gap=0, cols=80) as ask:
        assert ask.finish() == 0, (ask.stdout, ask.stderr)
        assert ask.stderr == b'', ask.stderr
        assert len(ask.requests) == 1 and ask.requests[0].get('stream') is True, ask.requests
        return painted_text(ask.stdout)


def check_multiline():
    multiline = (
        'Start ``\n雪  alpha\nbeta  \nclose\\\n`` finish.\n\n'
        'Also `left  \nright` here.'
    )
    expected = 'Start 雪  alpha\nbeta  \nclose\\ finish.\n\nAlso left  \nright here.'
    actual = terminal_text(multiline)
    assert actual == expected, ('multiline spans preserve rows and literal spaces', actual, expected)


def check_literals():
    literals = (
        'Left ``  a`b &amp; \\*  `` right; `\u00a0` kept.\n\n'
        '```\n`literal &amp; \\*`\n  two  spaces\n```'
    )
    actual = terminal_text(literals).split('\n')
    # Fenced rows may be padded to the terminal edge for their background.
    actual[2:] = [row.rstrip(' ') for row in actual[2:]]
    expected = ['Left  a`b &amp; \\*  right; \u00a0 kept.', '', '`literal &amp; \\*`', '  two  spaces']
    assert actual == expected, ('single-line and fenced literals stay literal', actual, expected)


def check_blank():
    for markdown in ('`\u00a0`\n`  `\n', '\u00a0\u2003\u3000\n'):
        actual = terminal_text(markdown)
        # Go may paint an ASCII fallback space for an empty code paragraph.
        # Do not use strip() or isspace(): they would hide the Unicode leak.
        assert actual.strip(' \n') == '', ('Unicode-only blank output', markdown, actual)


if __name__ == '__main__':
    check_multiline()
    check_literals()
    check_blank()
    print('OK: multiline code spans, literal code, and Unicode-only blank output')
