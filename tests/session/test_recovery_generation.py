#!/usr/bin/env python3
"""A resumed editor can retire a prepared save without losing the original."""

from contextlib import closing
import json
import sqlite3
import sys
import time

from recovery_fixture import RecoveryFixture, confirm_continuity, last_user, require_binary, send


def step(tty, prompt, expected):
    send(tty, prompt)
    tty.expect(expected, timeout=5)
    tty.expect_idle(timeout=4)


def journey(binary):
    first = 'Keep this original question.'
    stale = 'This answer will lose the generation race.'
    probe = 'Make a clean branch at the root.'
    check = 'Verify the untouched original.'

    def peer(body, index):
        assert last_user(body) == [first, stale, probe, check][index]
        visible = [row['content'] for row in body['input'] if row.get('role') in ('user', 'assistant')]
        if index == 2:
            assert visible == [probe], visible
        if index == 3:
            assert visible == [first, 'Original answer.', check], visible
        return ['Original answer.', 'Superseded answer.', 'New branch answer.', 'Original intact.'][index]

    with RecoveryFixture(binary, peer) as fx:
        with fx.launch() as old:
            confirm_continuity(old, fx)
            step(old, first, 'Original answer.')
            original = fx.session_detail()
            sid = original['session']['id']
            checkpoint, = fx.cwd.glob('*.b5a-*.json')
            with closing(sqlite3.connect(fx.db, timeout=1)) as db:
                db.execute('BEGIN IMMEDIATE')
                send(old, stale)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    prepared = json.loads(checkpoint.read_bytes())
                    if 'payload' in prepared:
                        break
                    old.read(.005)
                else:
                    raise AssertionError('no prepared append')
                assert prepared['payload']['next']['turns'] == 2
                with fx.launch('--resume=' + sid, agent=None) as new:
                    new.expect_idle(timeout=4)
                    send(new, '/undo')
                    new.expect('Removed the latest turn.', timeout=5)
                    successor = json.loads(checkpoint.read_bytes())['record']
                    assert successor['cursor'] == 0 and successor['nonce'] != prepared['payload']['record']['nonce']
                    db.rollback()
                    old.expect('Continuity save not confirmed', timeout=4)
                    assert fx.session_detail() == original and fx.posts == 2
                    step(old, 'Stale editor must stay blocked.', 'request not sent')
                    assert fx.posts == 2
                    step(new, probe, 'New branch answer.')
                    send(new, '/quit')
            send(old, '/quit')
        assert fx.session_detail(sid) == original
        branch = fx.session_detail('#2')
        assert branch['session']['id'] != sid
        assert [m['text_content'] for m in branch['messages']] == [probe, 'New branch answer.']
        with fx.launch('--resume=' + sid, agent=None) as cold:
            cold.expect_idle(timeout=4)
            step(cold, '/redo', 'Restored the undone turn.')
            step(cold, check, 'Original intact.')
            send(cold, '/quit')
        assert fx.posts == 4 and fx.session_detail('#2') == branch


if __name__ == '__main__':
    journey(require_binary(sys.argv))
    print('OK: superseded append vetoed, root divergence isolated, original redo preserved')
