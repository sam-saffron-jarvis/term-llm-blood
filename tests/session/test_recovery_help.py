#!/usr/bin/env python3
"""The branch controls are discoverable in the eligible chat, not globally."""

import sys

from recovery_fixture import B5BFixture, require_binary, send


def journey(binary):
    commands = ('/fork', '/undo', '/redo')
    with B5BFixture(binary, lambda *_: 'Unexpected request.') as fx:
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
            tty.send(b'\x10')
            tty.expect('Commands', timeout=4)
            palette = tty.screen()
            for command in commands:
                assert command in palette, palette
            for hint in ('effects remain', 'without replaying tools', 'without sending'):
                assert hint in palette, palette
            tty.send(b'\x1b')
            tty.expect_idle(timeout=5)
            send(tty, '/quit')
        proc = fx.run('chat', '--help', timeout=5)
        assert proc.returncode == 0 and not fx.posts
        assert b'storage enabled, see /help' in proc.stdout and not any(c.encode() in proc.stdout for c in commands)
    print('OK: eligible saved chat lists branch controls in help and palette; global help is conditional')


if __name__ == '__main__':
    journey(require_binary(sys.argv))
