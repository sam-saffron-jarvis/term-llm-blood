#!/usr/bin/env python3
"""Verify consent refusal, undo/redo and both local compaction modes in a PTY."""

from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat


def text_wire(body):
    return '\n'.join(m.get('content', '') for m in body['messages'] if isinstance(m.get('content'), str))


with tempfile.TemporaryDirectory(prefix='chat-compact-') as tmp, OfflineChat(
        Path(sys.argv[1]).resolve(), Path(tmp), cols=110, rows=30) as fx:
    with fx.launch() as tty:
        tty.expect_idle()
        tty.send(b'/continuity on\r')
        tty.expect('Enable operational continuity?')
        tty.send(b'n')
        tty.expect('Continuity declined.')
        for command in ('undo', 'redo', 'compact hard'):
            tty.send(f'/{command}\r'.encode())
            tty.expect(f'/{command.split()[0]} requires continuity.')
        assert not fx.requests and not fx.db.exists()
        tty.send(b'/quit\r')
    assert tty.code == 0

    # Older text is large enough for a meaningful reduction; a unique suffix
    # detects whether soft retained a raw recent exchange and hard removed it.
    old_tail = 'Older raw tail marker'
    recent_tail = 'Recent raw tail marker'
    replies = [('Original planning fact. ' * 55) + old_tail,
               'Record the baseline. ' * 55,
               'Retain all commitments. ' * 55,
               'Recent validation. ' * 55 + recent_tail]
    for reply in replies + ['Soft probe reply.', 'Hard probe reply.']:
        fx.reply(reply)
    with fx.launch() as tty:
        tty.expect_idle()
        tty.send(b'/continuity on\r')
        tty.expect('Enable operational continuity?')
        tty.send(b'y')
        tty.expect('Continuity on; waiting')
        for i in range(4):
            tty.send(f'Exchange {i + 1}\r'.encode())
            fx.wait_request(i)
            tty.expect_idle()
        saved_before = fx.db.read_bytes()
        tty.send(b'/compact hard extra\r')
        tty.expect('Usage: /compact [hard]')
        assert len(fx.requests) == 4 and fx.db.read_bytes() == saved_before
        tty.send(b'/undo\r')
        tty.expect('Removed the latest turn.')
        assert recent_tail not in tty.screen()
        tty.send(b'/redo\r')
        tty.expect('Restored the undone turn.')
        assert recent_tail in tty.screen()
        tty.send(b'/compact soft\r')
        tty.expect('Compacted working context;')
        assert len(fx.requests) == 4 and fx.db.read_bytes() == saved_before
        tty.send(b'Soft probe\r')
        tty.expect('Soft probe reply.')
        tty.expect_idle()
        soft = text_wire(fx.wait_request(4))
        assert '[Context Compaction]' in soft and recent_tail in soft and old_tail not in soft
        saved_after_soft = fx.db.read_bytes()
        tty.send(b'/compact hard\r')
        tty.expect('Compacted working context (hard);')
        assert len(fx.requests) == 5 and fx.db.read_bytes() == saved_after_soft
        tty.send(b'/undo\r')
        tty.expect('Cannot undo into compacted history.')
        tty.send(b'Hard probe\r')
        tty.expect('Hard probe reply.')
        tty.expect_idle()
        hard = text_wire(fx.wait_request(5))
        assert '[Context Compaction]' in hard and recent_tail not in hard and old_tail not in hard
        tty.send(b'/quit\r')
    assert tty.code == 0

print('OK: refusal had no effects; undo/redo restored local cursor; soft and hard compacted without provider requests')
