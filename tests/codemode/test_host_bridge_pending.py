#!/usr/bin/env python3
"""Hold two real worker requests past the first observation, then resume or cancel."""
import json
import sys
import threading

from background_fixture import approve_route
from host_bridge_fixture import (HostBridgeFixture, CODE_TOOLS, calls, enable_code, last_user, receipt, require_binary,
                         send, spawn, tool_names)


def check(binary, cancel, escape=False):
    worker = 'Return to the caller after the shared barrier.'
    roster = {'agents': [{'agent': 'developer', 'count': 2, 'prompt': worker}]}
    start = spawn('pending', "store('k','committed'); const r = await swarm.run(" +
                  json.dumps(roster) + '); return r.members.map(x => x.output);', max_wait=2)
    verify = spawn('verify', "return load('k') ?? 'clean';")
    release = threading.Event()
    next_calls = []

    def reply(body, index):
        if last_user(body) == worker:
            assert tool_names(body) == {'board_read', 'board_post'}
            assert index in (1, 2), 'replayed launch'
            assert release.wait(10), 'worker fixture timed out'
            return 'Result-' + str(index)
        if index == 0:
            return calls(start)
        if index == 3:
            row = receipt(body, start)
            assert row['status'] == 'yielded' and not row['output'] and not release.is_set(), row
            action = ('stop', 'cancel_script', {'cell_id': row['cell_id']}) if cancel else (
                'resume', 'wait_script', {'cell_id': row['cell_id'], 'max_wait': 6})
            next_calls.append(action)
            if not cancel and not escape:
                release.set()
            return calls(action)
        if escape and index == 4:
            # An explicit new user turn may inspect state; the interrupted
            # turn must not have auto-continued or replayed the team.
            assert last_user(body) == 'Check after Esc.' and release.is_set()
            # A previously observed spawn may remain as a paired historical
            # result; the interrupted wait and incomplete nested call may not.
            original = [item.get('call_id') for item in body['input'] if item.get('type') == 'function_call']
            assert original in ([], [start[0]]), original
            return calls(verify)
        if index == 4:
            row = receipt(body, next_calls[0])
            assert row['cell_id'] == receipt(body, start)['cell_id']
            if cancel:
                assert row['status'] == 'cancelled' and 'outcome_unknown' in row['error'], row
                release.set()
            else:
                assert row['status'] == 'completed' and sorted(json.loads(row['output'])) == ['Result-1', 'Result-2'], row
            return calls(verify)
        assert index == 5
        row = receipt(body, verify)
        assert row['status'] == 'completed' and row['output'] == ('clean' if cancel or escape else 'committed'), row
        return 'Pending team observed.'

    # Exercise both the fully explicit declaration and grouped family form.
    enabled = ('read_file', *CODE_TOOLS) if escape else ('read_file',)
    with HostBridgeFixture(binary, reply, enabled=enabled, delegate=True) as fx:
        try:
            with fx.launch() as tty:
                enable_code(tty, fx)
                send(tty, 'Start one team.')
                approve_route(tty, fx, 'swarm.run', roster, 1, contains=('w01', 'w02', 'board_read', 'board_post'))
                if escape:
                    tty.expect('wait_script', timeout=6)
                    assert fx.active == 2 and fx.posts == 4 and not release.is_set()
                    tty.send(b'\x1b')
                    tty.expect('Cancelled', timeout=3)
                    tty.expect_idle(timeout=3)
                    assert 'outcome_unknown' in tty.screen(), tty.screen()
                    assert next_calls[0][2]['cell_id'] in tty.screen(), tty.screen()
                    assert fx.posts == 4 and not release.is_set()
                    release.set()
                    send(tty, 'Check after Esc.')
                tty.expect('Pending team observed.', timeout=10)
                tty.expect_idle(timeout=5)
                assert fx.posts == 6 and fx.peak >= 2 and not fx.invocations()
                send(tty, '/quit')
        finally:
            release.set()


if __name__ == '__main__':
    binary = require_binary(sys.argv)
    check(binary, cancel=False)
    check(binary, cancel=True)
    check(binary, cancel=False, escape=True)
    print('OK: swarm.run yield/resume, cancel and Esc during wait_script; visible uncertainty, no relaunch or staged-state leak')
