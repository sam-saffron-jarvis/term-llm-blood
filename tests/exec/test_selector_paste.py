#!/usr/bin/env python3
"""Bracketed paste cannot approve exec: python3 -B tests/exec/test_selector_paste.py ./term-llm."""

from selector_driver import ITEMS, Session


MARKER = 'paste-executed.txt'
COMMAND = f"printf ran > {MARKER}"
ENABLE_PASTE = b'\x1b[?2004h'
DISABLE_PASTE = b'\x1b[?2004l'
items = [dict(ITEMS[0], command=COMMAND), *ITEMS[1:]]

with Session(items=items, stdout_pipe=True) as s:
    s.expect('> ' + COMMAND)
    s.expect('something else...')
    assert s.raw.rfind(ENABLE_PASTE) > s.raw.rfind(DISABLE_PASTE), 'selector did not enable bracketed paste'

    s.send(b'\x1b[200~\r\ny\r\x1b[201~')
    # A real navigation key must still work: neither a pasted Enter nor a
    # swallowed paste terminator should leave the selector unable to respond.
    s.send(b'\x1b[B')
    s.expect('> ' + ITEMS[1]['command'])
    s.send(b'\x1b')

    assert s.finish() == 0, s.text
    assert not (s.root / MARKER).exists(), 'bracketed paste executed the suggestion'
    assert not s.stdout, s.stdout
    assert len(s.requests) == 1, s.requests
    assert s.raw.rfind(DISABLE_PASTE) > s.raw.rfind(ENABLE_PASTE), 'cancel left bracketed paste enabled'

print('OK')
