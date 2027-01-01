#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_boundaries.py ./term-llm."""

import json
import re
from time import monotonic

from ask_driver import Ask


ANCHOR = 'Preview anchor.'
FIRST = ANCHOR + '\n\n**café &am'
SECOND = r'p;** via \* and &#x96EA;.' + '\n\n' + r'- `\* &amp;` literal'
THIRD = 'h\x1b]0;markdown-fixture-hidden\x07post. Entity pre&#27;雪 post.'
CONTROL_PREFIX = '\x1b[?7320'
RICH = [FIRST, SECOND + '\n\nControl pre' + CONTROL_PREFIX, THIRD]
GAP = 2.0

CSI = re.compile(r'\x1b\[([0-?]*)([ -/]*)([@-~])|[\s\S]')


def answer_on_screen(raw):
    # Replay the inline paint operations for this short fixture. Its rows fit
    # within the PTY, so there is no wrapping or scrolling to model. Stripping
    # ANSI alone would leave stale preview text in the captured transcript.
    rows = [[] for _ in range(24)]
    y = x = 0
    for token in CSI.finditer(raw.decode('utf-8')):
        params, intermediate, op = token.groups()
        if op:
            if op in 'mu' or params.startswith('?'):
                continue  # styles, keyboard protocol and private modes/queries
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
                end = min(x + (n or 1), len(rows[y]))
                rows[y][x:end] = [' '] * max(0, end - x)
            elif op == 'L':
                n = min(n or 1, len(rows) - y)
                rows[y:y] = [[] for _ in range(n)]
                del rows[-n:]
            else:
                raise AssertionError(('unhandled paint operation', token[0], raw))
        elif token[0] == '\r':
            x = 0
        elif token[0] == '\n':
            y += 1
        else:
            codepoint = ord(token[0])
            assert not (codepoint < 32 or 127 <= codepoint <= 159), ('unexpected control', token[0], raw)
            row = rows[y]
            row.extend([' '] * max(0, x + 1 - len(row)))
            row[x] = token[0]
            x += 1
    return '\n'.join(''.join(row).rstrip() for row in rows).rstrip('\n')


def check_success(s):
    assert s.finish(timeout=3 * GAP + 3) == 0, (s.stdout, s.stderr)
    assert s.stderr == b'', s.stderr
    assert len(s.requests) == 1 and s.requests[0].get('stream') is True, s.requests


def check_rich():
    started = monotonic()
    with Ask(turns=[RICH], tty=True, gap=GAP, split=19) as s:
        s.expect(ANCHOR, timeout=GAP)
        # The next delta cannot have been sent yet. Looking for two strings
        # in order after exit would also pass if rich output were buffered.
        assert monotonic() - started < GAP, ('no live preview', s.stdout)
        assert 'via * and 雪.' not in s.text, s.stdout
        check_success(s)

        # Check raw output from every frame, not just what survives repaint.
        for forbidden in (CONTROL_PREFIX.encode(), b'markdown-fixture-hidden', b'\x07'):
            assert forbidden not in s.stdout, ('provider control leaked', forbidden, s.stdout)
        # Entity decoding must not introduce a fresh ESC, either. Replay
        # rejects any bare ESC or other unexpected C0/C1 control byte.
        expected = (
            ANCHOR + '\n\ncafé & via * and 雪.\n\n'
            + r'• \* &amp; literal' + '\n\nControl prepost. Entity pre雪 post.'
        )
        actual = answer_on_screen(s.stdout)
        assert actual == expected, (actual, expected, s.stdout)


def check_literal_modes():
    with Ask(turns=[[FIRST, SECOND]], gap=0) as s:
        check_success(s)
        # Go and Blood differ only in how many final newlines they append.
        # Compare every byte of the Markdown itself.
        assert s.stdout.endswith(b'\n'), s.stdout
        assert s.stdout.rstrip(b'\n') == (FIRST + SECOND).encode('utf-8'), s.stdout

    # On a real TTY --json still writes only JSONL. Controls are encoded as
    # JSON escapes, not executed or removed from the machine-readable text.
    with Ask(args=['--json'], turns=[RICH], tty=True, gap=0) as s:
        check_success(s)
        assert not any(byte < 32 and byte not in (10, 13) for byte in s.stdout), s.stdout
        events = [json.loads(line) for line in s.stdout.splitlines()]
        assert events[0]['type'] == 'session.started' and events[-1]['type'] == 'done', events
        assert all(event['type'] != 'error' for event in events), events
        assert ''.join(event['text'] for event in events if event['type'] == 'text.delta') == ''.join(RICH), events


if __name__ == '__main__':
    check_literal_modes()
    check_rich()
    print('OK: live Markdown settles on the TTY; pipe and JSON keep literal Markdown')
