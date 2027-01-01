#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_narrow.py ./term-llm."""

import re
from unicodedata import combining, east_asian_width

from ask_driver import Ask
from cases import scenes


SGR = re.compile(r'\x1b\[[0-9;:]*m')
PTY_MODES = re.compile(r'\x1b\[\?(?:25|2004)[hl]')


def cell_width(text):
    # The inventory scene uses Latin, CJK and box-drawing characters.
    return sum(2 if east_asian_width(c) in ('W', 'F') else 1
               for c in text if not combining(c))


def compact(text):
    # A hard wrap can break a word; compare all non-padding characters.
    return ''.join(text.split())


def render_inventory(markdown, width, no_color):
    env = {'NO_COLOR': '1'} if no_color else {}
    with Ask(turns=[[markdown]], tty=True, cols=width, rows=50, gap=0, env=env) as s:
        assert s.finish() == 0, (width, s.stdout, s.stderr)
        assert len(s.requests) == 1 and s.requests[0].get('stream') is True, s.requests
        text = PTY_MODES.sub('', s.stdout.decode('utf-8'))
    if not no_color:
        text = SGR.sub('', text)
    # Only the expected terminal modes and, when enabled, SGR may appear.
    text = text.replace('\r', '')
    assert not re.search(r'[\x00-\x09\x0b-\x1f\x7f-\x9f]', text), repr(text)
    heading, table = text.strip('\n').split('\n\n', 1)
    assert heading == markdown.splitlines()[0], heading
    lines = table.splitlines()
    assert all(cell_width(line) <= width for line in lines), (width, lines)
    return lines


def check_records(lines, width, headers, rows):
    records = '\n'.join(lines).split('\n' + '─' * width + '\n')
    assert len(records) == len(rows), records
    wrapped = False
    for record, expected in zip(records, rows):
        fields = []
        for line in record.splitlines():
            if line.startswith(' '):
                assert fields, record
                label, parts = fields[-1]
                assert len(line) - len(line.lstrip(' ')) == cell_width(label) + 2, line
                parts.append(line.strip())
                wrapped = True
            else:
                label, value = line.split(': ', 1)
                fields.append((label, [value]))
        assert [label for label, _ in fields] == headers, record
        assert [compact(''.join(parts)) for _, parts in fields] == list(map(compact, expected)), record
    assert wrapped, records


def check_grid(lines, headers, rows):
    widths = [len(rule) for rule in lines[0][1:-1].split('┬')]
    assert len(widths) == len(headers) and min(widths) >= 3, lines
    rules = ['─' * n for n in widths]
    assert lines[0] == '┌' + '┬'.join(rules) + '┐', lines
    assert lines[-1] == '└' + '┴'.join(rules) + '┘', lines
    groups = '\n'.join(lines[1:-1]).split('\n├' + '┼'.join(rules) + '┤\n')
    assert len(groups) == len(rows) + 1, groups
    assert any('\n' in group for group in groups), groups
    for group, expected in zip(groups, [headers, *rows]):
        cells = [[] for _ in headers]
        for line in group.splitlines():
            assert line.startswith('│') and line.endswith('│'), line
            fragments = line[1:-1].split('│')
            assert list(map(cell_width, fragments)) == widths, line
            for cell, fragment in zip(cells, fragments):
                cell.append(fragment.strip())
        assert [compact(''.join(cell)) for cell in cells] == list(map(compact, expected)), group


def main():
    markdown, grid_width, _ = scenes['narrow']
    headers, _, *rows = ([cell.strip() for cell in line[1:-1].split('|')]
                         for line in markdown.splitlines() if line.startswith('|'))
    for no_color in (False, True):
        check_records(render_inventory(markdown, 24, no_color), 24, headers, rows)
        check_grid(render_inventory(markdown, grid_width, no_color), headers, rows)
    print('OK: narrow PTY inventory fits 24-column records and a 36-column grid')


if __name__ == '__main__':
    main()
