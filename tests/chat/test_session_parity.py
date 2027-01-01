#!/usr/bin/env python3
"""Matched real Go/Blood PTYs with isolated DBs and synthetic inference."""

import os
from pathlib import Path
import re
import sys
import tempfile

from chat_session_fixture import OfflineChat


FIRST = 'Plan a lantern'
SECOND = 'Keep it small'
ANSWER = 'Use a paper lantern.'
NAME = 'Lantern-Notes'
SAVED = f"Saved session as '{NAME}'."
ROWS, COLS = 24, 100
AGE = re.compile(r'\s+(?:now|just now|\d+[smhdw](?: ago)?)$')


def excerpt(tty, *marks):
    # Keep only stable rows containing authored landmarks, never the whole
    # terminal or request. Suppress volatile ID/date metadata on those rows.
    lines = []
    for line in tty.screen().splitlines():
        line = line.strip()
        if not any(mark in line for mark in marks):
            continue
        assert '\x1b' not in line
        line = re.sub(r'\b\d{6,8}-\d{6}(?:-[0-9a-f]+)?\b', '<id>', line)
        line = re.sub(r'\b\d{4}-\d\d-\d\d\b', '<date>', line)
        if NAME in line:
            line = AGE.sub('  <age>', line)
        lines.append(line)
    assert lines, marks
    return lines


def authored(request):
    return [m['content'] for m in request['messages'] if m['role'] == 'user']


def exercise(binary, root, variant):
    captures = {}
    browser = 'Resume Session' if variant == 'go' else 'Saved sessions'
    prompt = FIRST + '\n' + SECOND
    with OfflineChat(binary, root, variant, rows=ROWS, cols=COLS) as fixture:
        fixture.reply(ANSWER)
        fixture.reply('A compact plan is ready.')
        with fixture.launch() as tty:
            tty.expect('Type a message')
            tty.send(b'Plan a lanterX\x7fn\nKeep it small')
            tty.expect(SECOND)
            tty.expect(FIRST)
            captures['multiline edit before send'] = excerpt(tty, FIRST, SECOND)
            assert not fixture.requests, fixture.requests
            tty.send(b'\r')
            first = authored(fixture.wait_request(0))
            assert first == [prompt], first
            tty.expect(ANSWER)
            tty.expect('Type a message')
            tty.send(b'/save Lantern Notes\r')
            tty.expect(SAVED)
            captures['metadata save'] = excerpt(tty, SAVED)
            tty.send(b'/quit\r')

        with fixture.launch() as tty:
            tty.expect('Type a message')
            tty.send(b'/resume\r')
            tty.expect(browser)
            tty.expect(NAME)
            # Go may select the newly created empty conversation first.
            rows = [line for line in tty.screen().splitlines() if re.match(r'^\s*>?\s*#\d+ ', line)]
            current, = (i for i, line in enumerate(rows) if re.match(r'^\s*>', line))
            target, = (i for i, line in enumerate(rows) if NAME in line)
            if current != target:
                tty.send((b'\x1b[B' if target > current else b'\x1b[A') * abs(target - current))
                target_row = re.match(r'^\s*#\d+\s+' + NAME, rows[target])[0].strip()
                tty.expect(('>  ' if variant == 'go' else '> ') + target_row)
            captures['named browser after restart'] = excerpt(tty, browser, NAME)
            tty.send(b'\r')
            tty.expect(ANSWER)
            tty.expect('Type a message')
            tty.send(b'\x1b[A')
            tty.expect(SECOND)
            tty.send(b', please')
            tty.expect(SECOND + ', please')
            captures['recalled draft after editing'] = excerpt(tty, SECOND + ', please')
            tty.send(b'\r')
            second = authored(fixture.wait_request(1))
            assert second == [prompt, prompt + ', please'], second
            tty.expect('A compact plan is ready.')
            tty.expect('Type a message')
            tty.send(b'/quit\r')
        assert len(fixture.requests) == 2, fixture.requests
    return captures


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('usage: GO_TERM_LLM=/absolute/path/to/go-term-llm python3 -B tests/chat/test_session_parity.py ./term-llm')
    go = os.environ.get('GO_TERM_LLM')
    if not go:
        raise SystemExit('GO_TERM_LLM is required for real Go/Blood chat parity')
    with tempfile.TemporaryDirectory(prefix='chat-n08-parity-') as tmp:
        root = Path(tmp)
        for binary, variant in ((sys.argv[1], 'blood'), (go, 'go')):
            captures = exercise(binary, root / variant, variant)
            print(f'[{variant}: {COLS}x{ROWS}, xterm-256color, NO_COLOR]', flush=True)
            for checkpoint, lines in captures.items():
                print(checkpoint + ':\n  ' + '\n  '.join(lines), flush=True)
    print('OK: matched authored multiline and edited recall bytes, save confirmation, and named browser/resume landmarks')
