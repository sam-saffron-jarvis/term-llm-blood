#!/usr/bin/env python3
"""One mixed round and a later retained round use the same native binding."""

import json
import sys

from recovery_fixture import (RecoveryFixture, calls, confirm_continuity, enable_profile,
                         last_user, replay, require_binary, send, tool_names, watch_effect)
from test_recovery_crash import review


def journey(binary):
    first, denied, later = specs = tuple(
        (f'edit_{name}', 'edit_file', dict(path=f'{name}.txt', old_text='Seed', new_text=f'Changed {name}'))
        for name in ('orchard', 'field', 'valley'))
    goal = 'Update our markers after review.'
    probes = ('Check the saved evidence.', 'Check the evidence after restarting.')
    def edited(spec, live=False):
        path = (fx.cwd / spec[2]['path']).resolve() if live else spec[2]['path']
        return f'Edited {path}: replaced 1 lines with 1 lines.'

    def peer(body, index):
        if index <= 2:
            assert last_user(body) == goal and tool_names(body) == {'edit_file'}
            if index == 0:
                return calls(first, denied)
            if index == 1:
                assert replay(body, first) == edited(first, live=True)
                assert 'denied' in replay(body, denied).lower()
                return calls(later)
            assert replay(body, later) == edited(later, live=True)
            return 'Marker review finished.'
        assert last_user(body) == probes[index - 3]
        assert tool_names(body) == ({'edit_file'} if index == 3 else set())
        return 'Evidence inspected.'

    with RecoveryFixture(binary, peer, enabled=('edit_file',)) as fx:
        a, b, c = targets = [fx.cwd / spec[2]['path'] for spec in specs]
        for target in targets:
            target.write_text('Seed\n')
        with watch_effect(a) as wa, watch_effect(b) as wb, watch_effect(c) as wc:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                confirm_continuity(tty, fx)
                send(tty, goal)
                for spec, target, decision, posts in zip(specs, targets, (b'y', b'n', b'y'), (1, 1, 2)):
                    tty.expect(target.name, timeout=5)
                    review(tty, fx, spec, target, 'Seed\n', posts)
                    tty.send(decision)
                tty.expect('Marker review finished.', timeout=6)
                tty.expect_idle(timeout=4)
                assert (len(wa()), len(wb()), len(wc())) == (1, 0, 1)
                send(tty, probes[0])
                tty.expect('Evidence inspected.', timeout=5)
                tty.expect_idle(timeout=4)
                send(tty, '/quit')
            with fx.launch('--resume=' + fx.session_id(), agent=None) as cold:
                cold.expect_idle(timeout=5)
                assert fx.posts == 4
                send(cold, probes[1])
                fx.wait_request(4, timeout=5)
                cold.expect_idle(timeout=5)
                send(cold, '/quit')
            assert fx.posts == 5 and not wa() and not wb() and not wc()
            assert [t.read_text() for t in targets] == ['Changed orchard\n', 'Seed\n', 'Changed valley\n']
            for body in fx.requests[3:]:
                assert replay(body, later) == edited(later)
                assert [i['call_id'] for i in body['input'] if 'call_id' in i] == [later[0]] * 2
                wire = json.dumps(body['input'])
                assert 'Changed orchard' not in wire and 'Changed field' not in wire
                note, = (row['content'] for row in body['input'] if str(row.get('content')).startswith(
                    '[Operational Recovery]'))
                assert [line for line in note.splitlines() if 'action edit_file:' in line] == [
                    '- action edit_file: completed [orchard.txt]',
                    '- action edit_file: failed [field.txt]',
                ], note
    print('OK: mixed-round edit and denial retained once, later edit paired once, live and cold; no replay')


if __name__ == '__main__':
    journey(require_binary(sys.argv))
