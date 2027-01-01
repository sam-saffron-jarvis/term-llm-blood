#!/usr/bin/env python3
"""PTY transcript panel: /transcript, g/G scrolling, q close, no requests.

Run with python3 -B tests/chat/test_inspect_transcript.py ./term-llm.
"""

import time

from chat_driver import Chat

EXCHANGES = 8
QUESTIONS = [
    f'Q{i:02d}-ASK exchange {i} for the transcript panel'
    for i in range(1, EXCHANGES + 1)
]
ANSWERS = [
    '\n'.join(
        f'A{i:02d}-ROW{j:02d} recorded line {j} of exchange {i}'
        for j in range(1, 13)
    )
    for i in range(1, EXCHANGES + 1)
]
TURNS = [[answer] for answer in ANSWERS] + [['WIRE-OK after transcript close']]
FOLLOW_UP = 'follow up after closing transcript'


class Screen:
    """Small fixed-size terminal emulator for the chat's CUP row painter."""

    def __init__(self, raw, cols=80, rows=24):
        self.cols, self.rows = cols, rows
        self.grid = [[' '] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.wrap = False
        text = raw.decode('utf-8', 'replace')
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == '\x1b':
                i = self._escape(text, i)
            elif ch == '\r':
                self.c = 0
                self.wrap = False
                i += 1
            elif ch == '\n':
                self._next_row()
                i += 1
            elif ch == '\b':
                self.c = max(0, self.c - 1)
                self.wrap = False
                i += 1
            elif ord(ch) < 32 or ch == '\x7f':
                i += 1
            else:
                if self.wrap:
                    self.c = 0
                    self._next_row()
                    self.wrap = False
                self.grid[self.r][self.c] = ch
                if self.c + 1 < self.cols:
                    self.c += 1
                else:
                    self.wrap = True
                i += 1

    def _next_row(self):
        self.r += 1
        if self.r >= self.rows:
            self.grid.pop(0)
            self.grid.append([' '] * self.cols)
            self.r = self.rows - 1

    def _escape(self, text, i):
        n = len(text)
        if i + 1 >= n:
            return n
        kind = text[i + 1]
        if kind == '[':
            j = i + 2
            while j < n and not ('@' <= text[j] <= '~'):
                j += 1
            if j >= n:
                return n
            params, final = text[i + 2:j], text[j]
            self.wrap = False
            if final in 'Hf':
                parts = params.split(';')
                row = int(parts[0]) if parts[0] else 1
                col = int(parts[1]) if len(parts) > 1 and parts[1] else 1
                self.r = min(max(row - 1, 0), self.rows - 1)
                self.c = min(max(col - 1, 0), self.cols - 1)
            elif final == 'J' and params in ('2', '3'):
                self.grid = [[' '] * self.cols for _ in range(self.rows)]
                self.r = self.c = 0
            elif final == 'K':
                if params == '2':
                    self.grid[self.r] = [' '] * self.cols
                elif params in ('', '0'):
                    self.grid[self.r][self.c:] = [' '] * (self.cols - self.c)
            return j + 1
        if kind == ']':
            j = i + 2
            while j < n:
                if text[j] == '\x07':
                    return j + 1
                if text[j] == '\x1b' and j + 1 < n and text[j + 1] == '\\':
                    return j + 2
                j += 1
            return n
        return min(i + 2, n)

    @property
    def text(self):
        return '\n'.join(''.join(row).rstrip() for row in self.grid)


def view(s):
    return Screen(s.raw).text


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.025)
    assert len(s.requests) == count, ('wrong request count', count, len(s.requests))
    return s.requests[count - 1]


def wait_screen(s, predicate, label, timeout=5):
    end = time.monotonic() + timeout
    while True:
        s.read(.025)
        screen = view(s)
        if predicate(screen):
            return screen
        if time.monotonic() >= end:
            raise AssertionError((label, screen))


def last_user(body):
    messages = body.get('messages') or []
    assert messages and messages[-1].get('role') == 'user', messages[-2:]
    return messages[-1].get('content')


with Chat(args=(), turns=TURNS, start=.05, gap=.04, cols=80, rows=24,
          env=None, config_suffix='') as s:
    for i, question in enumerate(QUESTIONS, 1):
        s.send(question)
        s.send('\r')
        assert last_user(wait_requests(s, i)) == question, 'question changed on the wire'
        wait_screen(s, lambda text, i=i: f'A{i:02d}-ROW12' in text,
                    f'answer {i} on chat screen')
        s.read(.08)
    total = len(QUESTIONS)
    assert len(s.requests) == total

    # /transcript opens a full-screen view at the end of a long conversation.
    s.send('/transcript')
    s.send('\r')
    opened = wait_screen(
        s,
        lambda text: 'Transcript' in text and 'A08-ROW12' in text,
        'transcript view open at bottom')
    assert 'A01-ROW01' not in opened, 'transcript should open at its bottom'
    assert len(s.requests) == total, 'opening transcript sent a request'

    # g jumps to the start of the long transcript.
    s.send('g')
    top = wait_screen(
        s,
        lambda text: 'Transcript' in text and 'A01-ROW01' in text,
        'transcript scrolled to top')
    assert 'A08-ROW12' not in top, 'top of transcript still showed the last exchange'
    assert len(s.requests) == total, 'g sent a request'

    # G returns to the end.
    s.send('G')
    bottom = wait_screen(
        s,
        lambda text: 'Transcript' in text and 'A08-ROW12' in text,
        'transcript scrolled back to bottom')
    assert 'A01-ROW01' not in bottom, 'G did not move away from the first exchange'
    assert len(s.requests) == total, 'G sent a request'

    # q closes the panel and returns to the chat without sending anything.
    s.send('q')
    closed = wait_screen(
        s,
        lambda text: 'Transcript' not in text and 'A08-ROW12' in text,
        'transcript closed back to chat')
    assert len(s.requests) == total, 'q sent a request'

    # The chat is still live and the composer did not inherit panel keys.
    s.send(FOLLOW_UP)
    s.send('\r')
    body = wait_requests(s, total + 1)
    assert last_user(body) == FOLLOW_UP, ('panel keys leaked into composer', last_user(body))
    wait_screen(s, lambda text: 'WIRE-OK after transcript close' in text,
                'follow-up answer after closing transcript')
    assert len(s.requests) == total + 1

    s.read(.25)  # Wait for the terminal SSE event, not just the last content delta.
    assert s.quit() == 0, 'chat did not exit cleanly'

print('OK: /transcript scrolls a long transcript with g/G, closes on q, and sends no request')
