#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_blood.py ./term-llm."""

import re
import sys

from ask_driver import Ask
from test_markdown_code import painted_text


CODE_SPAN = re.compile(r'\x1b\[48;5;236m\x1b\[38;2;([0-9;]+)m([^\x1b]*)\x1b\[0m')
FG_RGB = re.compile(r'\x1b\[(?:[0-9;]*;)?38;2;(\d+);(\d+);(\d+)(?:;[0-9;]*)?m')

BLUE = '102;217;239'
WHITE = '248;248;242'
GREEN = '166;226;46'
PINK = '252;98;154'
YELLOW = '230;219;116'
PURPLE = '174;129;255'
GRAY = '156;153;139'


def contrast_on_236(r, g, b):
    def lin(v):
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    l1 = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    l2 = 0.2126 * lin(0x30) + 0.7152 * lin(0x30) + 0.0722 * lin(0x30)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def render_raw(markdown):
    with Ask(turns=[[markdown]], tty=True, gap=0, cols=100) as ask:
        assert ask.finish() == 0, (ask.stdout, ask.stderr)
        assert ask.stderr == b'', ask.stderr
        return ask.stdout


def extract_tokens(raw):
    text = raw.decode('utf-8', 'replace')
    rows = []
    for line in text.splitlines():
        if '48;5;236m' not in line:
            continue
        toks = []
        for m in CODE_SPAN.finditer(line):
            color, value = m.group(1), m.group(2)
            if toks and toks[-1][1] == color:
                toks[-1] = (toks[-1][0] + value, color)
            else:
                toks.append((value, color))
        rows.append((''.join(v for v, _ in toks), [(v, c) for v, c in toks if v.strip()]))
    return rows


def check_blood_highlighting():
    md = (
        '```blood\n'
        'namespace shop.cart\n'
        '/// A line item.\n'
        '@derive(Copy, Eq)\n'
        'pub struct Line {\n'
        '    qty: u64 = 16_777_216\n'
        '}\n'
        'const MAX_LINES: u64 = 0x10u64\n'
        'pub fn Line.total(l: Line) -> buf fails { NotFound } {\n'
        '    let ch: u8 = \'\\n\'\n'
        '    let x = a.default + std.test.TempDir\n'
        '    let y = all { a() } + let all = 1\n'
        '    if l.qty is .Some(v) { with_timeout; default; Self; true }\n'
        '}\n'
        '```\n'
    )
    raw = render_raw(md)
    plain = painted_text(raw)
    for expected in ('namespace shop.cart', 'pub struct Line {', 'const MAX_LINES: u64 = 0x10u64'):
        assert expected in plain, (expected, plain)

    # Every foreground ANSI color emitted in the code block must meet WCAG AA 4.5:1 on ANSI 236.
    fg_matches = FG_RGB.findall(raw.decode('utf-8', 'replace'))
    assert fg_matches, 'expected ANSI truecolor escapes in Blood code block'
    for r, g, b in fg_matches:
        c = contrast_on_236(int(r), int(g), int(b))
        assert c >= 4.5, (r, g, b, c)

    rows = extract_tokens(raw)

    def has(line_substr, token, color, occurrence=0):
        matched = [toks for text, toks in rows if line_substr in text]
        assert matched, (line_substr, [text for text, _ in rows])
        line = ''.join(t for t, _ in matched[0])
        colors = [c for t, c in matched[0] for _ in t]
        pos = -1
        for _ in range(occurrence + 1):
            pos = line.find(token, pos + 1)
            assert pos >= 0, (token, occurrence, line)
        got = set(colors[pos:pos + len(token)])
        assert got == {color}, f'token {token!r} (occ {occurrence}) in {line!r}: got {got}, want {color}'

    has('namespace', 'namespace', PINK)
    has('namespace', 'shop.cart', WHITE)
    has('A line item', '/// A line item.', GRAY)
    has('@derive', '@derive', GREEN)
    has('@derive', 'Copy', WHITE)
    has('@derive', 'Eq', WHITE)
    has('pub struct', 'pub', BLUE)
    has('pub struct', 'struct', BLUE)
    has('pub struct', 'Line', GREEN)
    has('16_777_216', 'u64', BLUE)
    has('MAX_LINES', 'MAX_LINES', BLUE)
    has('Line.total', 'buf', BLUE)
    has('Line.total', 'NotFound', WHITE)
    has('let ch', "'\\n'", YELLOW)
    has('a.default', 'default', WHITE)
    has('std.test.TempDir', 'test', WHITE)
    has('std.test.TempDir', 'TempDir', GREEN)
    has('let all', 'all', BLUE, occurrence=0)
    has('let all', 'all', WHITE, occurrence=1)
    has('.Some', 'Some', BLUE)
    has('with_timeout', 'with_timeout', BLUE)
    has('with_timeout', 'default', BLUE)
    has('with_timeout', 'Self', BLUE)
    has('with_timeout', 'true', BLUE)


def check_blood_fence_aliases():
    for fence in ('Blood', 'package.blood'):
        raw = render_raw(f'```{fence}\npub fn main() -> u8 {{ 0 }}\n```\n')
        rows = extract_tokens(raw)
        assert rows and any(t.strip() == 'pub' and c == BLUE for t, c in rows[0][1]), (fence, rows)


if __name__ == '__main__':
    check_blood_highlighting()
    check_blood_fence_aliases()
    print('OK: Blood Markdown syntax highlighting matches Go Monokai tokens and contrast')
