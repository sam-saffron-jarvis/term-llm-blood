#!/usr/bin/env python3
"""A side question can use bounded dialogue, not tools, files, or main session storage."""

from base64 import b64encode
from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat


with tempfile.TemporaryDirectory(prefix='chat-side-') as tmp, OfflineChat(
        Path(sys.argv[1]).resolve(), Path(tmp), cols=100) as fx:
    fx.reply('Main answer one.')
    fx.reply('Side answer one.')
    fx.tool('write_file', {'path': 'side-write.txt', 'content': 'must not exist'})
    fx.reply('Side answer two.')
    fx.reply('Main answer two.')
    # Force the terminal clipboard protocol instead of touching a real clipboard.
    fx.env['SSH_CONNECTION'] = 'loopback fixture'
    with fx.launch() as tty:
        raw = []
        feed = tty.frame.feed

        def capture(data):
            raw.append(data)
            feed(data)

        tty.frame.feed = capture
        tty.expect_idle()
        (fx.cwd / 'attach.txt').write_text('attachment-only marker\n', encoding='utf-8')
        tty.send(b'/file attach.txt\r')
        tty.expect('Directory Access')
        tty.send(b'\r')
        tty.expect('Attached attach.txt')
        tty.send(b'Main question one\r')
        tty.expect('Main answer one.')
        tty.expect_idle()
        assert 'attachment-only marker' in str(fx.wait_request(0))
        db_before = fx.db.read_bytes()

        tty.send(b'/side First side question\r')
        tty.expect('Side answer one.')
        tty.expect_idle()
        first = fx.wait_request(1)
        assert not first.get('tools') and 'attachment-only marker' not in str(first)
        assert [m['content'] for m in first['messages'][1:]] == [
            'Main question one', 'Main answer one.', 'First side question']

        tty.send(b'Try a tool\r')
        tty.expect('Side questions cannot use tools.')
        assert not (fx.cwd / 'side-write.txt').exists()
        assert len(fx.requests) == 3 and fx.db.read_bytes() == db_before

        tty.send(b'Side follow-up\r')
        tty.expect('Side answer two.')
        tty.expect_idle()
        followup = fx.wait_request(3)
        assert 'First side question' in str(followup) and 'Side answer one.' in str(followup)
        assert 'Try a tool' not in str(followup)
        tty.send(b'\x19')
        tty.expect('Copied latest response')
        osc = ''.join(raw)
        assert b64encode(b'Side answer two.').decode() in osc
        assert b64encode(b'Main answer one.').decode() not in osc
        tty.send(b'\x1b')
        tty.expect('Main answer one.')
        tty.send(b'/side\r')
        tty.expect('Side answer two.')
        assert len(fx.requests) == 4 and fx.db.read_bytes() == db_before
        tty.send(b'\x18')
        tty.expect('Press Ctrl+X again')
        assert 'Side answer two.' in tty.screen()
        tty.send(b'\x18')
        tty.expect('No messages yet.')
        tty.send(b'side draft\x03')
        tty.expect('Main answer one.')
        tty.send(b'/side\r')
        tty.expect('side draft')
        tty.send(b'\x1b')
        tty.expect('Type a message')
        assert 'side draft' not in tty.screen()
        tty.send(b'\x1b')
        tty.expect('Main answer one.')
        tty.send(b'Main question two\r')
        tty.expect('Main answer two.')
        tty.expect_idle()
        main_again = fx.wait_request(4)
        assert 'First side question' not in str(main_again) and 'Side follow-up' not in str(main_again)
        assert 'Main answer one.' in str(main_again)
        tty.send(b'/quit\r')
    assert tty.code == 0

with tempfile.TemporaryDirectory(prefix='chat-side-busy-') as tmp, OfflineChat(
        Path(sys.argv[1]).resolve(), Path(tmp), cols=100) as fx:
    fx.stall('Private partial.')
    fx.reply('Literal side response.')
    with fx.launch() as tty:
        tty.expect_idle()
        tty.send(b'/side Start side stream\r')
        tty.expect('Private partial.')
        tty.send(b'/help\r')
        tty.expect('/help')
        assert 'Slash commands' not in tty.screen() and len(fx.requests) == 1
        tty.send(b'\x1b')
        tty.expect('Side question cancelled.')
        assert '/help' in tty.screen()
        tty.send(b'\r')
        tty.expect('Literal side response.')
        assert [m['content'] for m in fx.wait_request(1)['messages'][1:]] == ['/help']
        tty.send(b'\x1b')
        tty.expect('No messages yet.')
        tty.send(b'/quit\r')
    assert tty.code == 0 and not fx.db.exists()

print('OK: side modal and follow-up remained private; tool attempt was not executed')
