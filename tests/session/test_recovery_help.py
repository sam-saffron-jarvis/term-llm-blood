#!/usr/bin/env python3
"""Check that eligible chat adds recovery guidance to shared branch command help."""

import sys
import time

from recovery_fixture import RecoveryFixture, require_binary, send


def journey(binary):
    commands = ('/fork', '/undo', '/redo')
    with RecoveryFixture(binary, lambda *_: 'Unexpected request.') as fx:
        with fx.launch(rows=56) as tty:
            tty.expect_idle(timeout=5)
            send(tty, '/help')
            tty.expect('Operational continuity', timeout=4)
            panel = tty.screen()
            for command in commands:
                assert command in panel, panel
            assert 'no rollback or replay' in panel and 'original path is kept' in panel, panel
            tty.send(b'\x1b')
            tty.expect_idle(timeout=5)
            # Go uses a bounded completion popup, so later entries are found
            # by filtering rather than requiring the entire catalog on screen.
            for command, description in zip(commands, (
                'Create a parallel continuation', 'Remove the latest user turn', 'Restore the turn removed',
            )):
                tty.send(b'\x10')
                tty.expect('Commands', timeout=4)
                tty.send(command[1:].encode())
                tty.expect(description, timeout=4)
                tty.send(b'\x1b')  # Dismiss choices.
                time.sleep(0.12)  # Two separate legacy Esc keys, not one escape sequence.
                tty.send(b'\x1b')  # Clear the still-editable slash draft.
                tty.expect('Type a message', timeout=5)
            send(tty, '/quit')
        proc = fx.run('chat', '--help', timeout=5)
        assert proc.returncode == 0 and not fx.posts
        # Go's CLI help and interactive help are independent. The branch
        # commands above are exercised inside chat, not in cmd/chat.go's Long.
        assert b"Slash commands:" in proc.stdout
        assert b"/tree" in proc.stdout
        assert b'original path is kept' not in proc.stdout
    print('OK: help and completions list branch controls; eligible chat adds recovery safety guidance')


if __name__ == '__main__':
    journey(require_binary(sys.argv))
