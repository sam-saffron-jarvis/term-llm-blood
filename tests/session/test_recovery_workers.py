#!/usr/bin/env python3
"""Hard-kill real background team workers with queued steering; recover without replay."""

import json
import os
import re
import secrets
import select
import signal
import sys
from threading import Event
import time

from background_fixture import MODEL, approve_route, has_result, opt_in
from recovery_fixture import (RecoveryFixture, calls, confirm_continuity, enable_profile, hard_kill,
                          last_user, replay, require_binary, send, tool_names, wire_route)
from profile_tools_fixture import AGENT, SYSTEM, declarations, put
from test_swarm_cancel import track_children


PIN = 'chatgpt:' + MODEL
START = 'Start the synthetic roster check in the background.'
STARTED = 'The roster check is running.'
GUIDE = 'Queue an adjustment for the first roster member.'
RECOVER = 'Report the stopped roster status without starting any work.'
RECOVERED = 'The old roster is historical; nothing is being retried.'
FRESH = 'Propose a separate check for terminal approval.'
DENIED = 'The separate check was declined.'


def install_advanced(fx):
    bundle = fx.config.parent / 'agents' / AGENT
    bundle.mkdir(mode=0o700)
    put(bundle / 'agent.yaml', f'''\
name: {AGENT}
description: Synthetic advanced worker profile
max_turns: 32
spawn: {{max_parallel: 2, max_swarm_parallel: 2}}
tools:
  enabled: [read_file, glob, grep, spawn_agent, spawn_script]
  custom: {json.dumps(declarations()[:2])}
''')
    put(bundle / 'system.md', SYSTEM + '\n')


def settle(tty, text):
    tty.expect(text, timeout=6)
    tty.expect_idle(timeout=5)


def workers_exited(tracked):
    poller = select.poll()
    pending = set(tracked.values())
    for fd in pending:
        poller.register(fd, select.POLLIN)
    until = time.monotonic() + 3
    while pending and time.monotonic() < until:
        for fd, events in poller.poll(max(0, int(1000 * (until - time.monotonic())))):
            assert events & select.POLLIN, (fd, events)
            pending.remove(fd)
            poller.unregister(fd)
    assert not pending, 'fixture worker survived its chat parent SIGKILL'


def assert_recovery(body, identity, private_markers):
    assert SYSTEM in body['input'][0]['content'], 'cold launch did not restore the same profile'
    assert not tool_names(body), 'previous live grants survived cold restart'
    note, = [item for item in body['input'] if str(item.get('content', '')).startswith(
        '[Operational Recovery]\n')]
    assert note['type'] == 'message' and note['role'] == 'user', note
    assert 'earlier consent does not authorize it' in note['content'], note
    rows = [line for line in note['content'].splitlines()
            if line.startswith(f"- worker {identity['handle']}:")]
    worker, = [line for line in rows if 'interrupted' in line]
    assert all(text in worker for text in ('outcome_unknown', 'generation 1', 'w01', 'w02')), worker
    steer, = [line for line in rows if 'queued' in line]
    assert all(text in steer for text in ('outcome_unknown', 'generation 1', 'w01', 'steering sequence 1')), steer
    assert not any('ended' in line for line in rows), rows
    assert not any(item['type'] in ('function_call', 'function_call_output') for item in body['input'])
    messages = [(item.get('role'), item.get('content')) for item in body['input'] if item != note]
    assert messages[1:] == [('user', START), ('assistant', STARTED), ('user', RECOVER)], messages
    wire = json.dumps(body['input'])
    assert all(marker not in wire for marker in private_markers), wire


def journey(binary):
    nonce = ' '.join(f'{secrets.randbelow(10000):04d}' for _ in range(5))
    assignments = [f'Private roster instruction {slot}: {nonce}' for slot in ('one', 'two')]
    direction = 'Private pending steering direction ' + nonce
    late = 'Private output held until after the old chat was killed ' + nonce
    fresh_task = 'Perform the separate synthetic roster review.'
    spawn = ('old_roster_launch', 'swarm_run', dict(background=True, wake=True, agents=[
        dict(agent='developer', model=PIN, prompt=prompt) for prompt in assignments]))
    fresh = ('fresh_roster_review', 'spawn_agent', dict(agent_name='developer', prompt=fresh_task, wait=0))
    release, steering_round = Event(), Event()
    identity = {}
    private_markers = (*assignments, direction, late, spawn[0], 'old_roster_steer')

    def steer():
        return ('old_roster_steer', 'continue_agent', dict(**identity, member='w01', prompt=direction))

    def peer(body, index):
        prompt = last_user(body)
        wire_route(body, PIN)
        if prompt in assignments:
            assert index in (1, 2, 3) and not release.is_set(), ('unexpected worker inference', index, prompt)
            assert direction not in json.dumps(body['input'])
            assert release.wait(22), 'worker response gate timed out'
            return late
        if index == 0:
            assert prompt == START and 'swarm_run' in tool_names(body)
            return calls(spawn)
        if prompt == START and index in (1, 2, 3):
            receipt = json.loads(replay(body, spawn))
            assert re.fullmatch(r'team-[1-9]\d*', receipt['handle']) and receipt['generation'] == 1, receipt
            identity.update(handle=receipt['handle'], generation=receipt['generation'])
            return STARTED
        if index == 4:
            assert prompt == GUIDE and 'continue_agent' in tool_names(body)
            return calls(steer())
        if index == 5:
            assert prompt == GUIDE
            receipt = json.loads(replay(body, steer()))
            assert receipt['handle'] == identity['handle'] and receipt['generation'] == 1, receipt
            assert receipt['status'] == 'running' and receipt['steering'] == 'queued', receipt
            assert receipt['steering_sequence'] == 1 and receipt['member'] == 'w01', receipt
            steering_round.set()
            assert release.wait(22), 'parent response gate timed out'
            return late
        if index == 6:
            assert prompt == RECOVER
            assert_recovery(body, identity, private_markers)
            return RECOVERED
        if index == 7:
            assert prompt == FRESH and 'spawn_agent' in tool_names(body)
            return calls(fresh)
        assert index == 8 and prompt == FRESH, ('unexpected replay or extra inference', index, prompt)
        assert 'denied' in replay(body, fresh).lower()
        return DENIED

    with RecoveryFixture(binary, peer) as fx:
        install_advanced(fx)
        tracked = {}
        try:
            with fx.launch(agent=AGENT) as tty:
                opt_in(tty, fx)
                confirm_continuity(tty, fx)
                send(tty, START)
                approve_route(tty, fx, spawn[1], spawn[2], expected_posts=1, contains=(PIN,))
                settle(tty, STARTED)
                fx.wait_request(3)
                assert fx.posts == 4 and fx.active == 2
                assert sorted(last_user(body) for body in fx.requests[1:]) == sorted([START, *assignments])
                sid = fx.session_id()
                track_children(tty.pid, tracked)
                assert len(tracked) == 2, 'loopback requests did not belong to two live PTY children'
                send(tty, GUIDE)
                approve_route(tty, fx, 'continue_agent', steer()[2], expected_posts=5, contains=(PIN, 'w01'))
                assert steering_round.wait(6), 'no real queued steering receipt reached the provider'
                assert fx.posts == 6 and fx.active == 3, 'a held response escaped the crash boundary'
                hard_kill(tty)
                workers_exited(tracked)
        finally:
            # PIDfds only identify children of this exact disposable chat. The
            # native workers set parent-death SIGKILL; this is failure cleanup.
            for fd in tracked.values():
                try:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                finally:
                    os.close(fd)
            release.set()

        assert tty.code == -signal.SIGKILL and fx.posts == 6
        with fx.launch('--resume=' + sid, agent=None) as restarted:
            restarted.expect_idle(timeout=5)
            assert restarted.pid != tty.pid and fx.posts == 6, 'work was sent on cold resume'
            assert 'interrupted workers' in restarted.frame.visible_history(), restarted.screen()
            assert not any(name in restarted.screen() for name in ('Allow swarm_run?', 'Allow continue_agent?'))
            send(restarted, RECOVER)
            settle(restarted, RECOVERED)
            assert fx.posts == 7

            send(restarted, '/profile on')
            restarted.expect('before the first turn', timeout=4)
            assert fx.posts == 7
            send(restarted, '/quit')
        with fx.launch('--resume=' + sid, agent=None) as restarted:
            # A current local profile grant is not an action approval. Deny a
            # genuinely proposed launch and prove no new worker POST occurred.
            enable_profile(restarted, fx, names=('spawn_agent',))
            send(restarted, FRESH)
            approve_route(restarted, fx, 'spawn_agent', fresh[2], expected_posts=8,
                          contains=('pinned parent model',), decision=b'n')
            settle(restarted, DENIED)
            assert fx.posts == 9
            send(restarted, '/quit')
        assert fx.posts == 9
        assert [last_user(body) for body in fx.requests[6:]] == [RECOVER, FRESH, FRESH]
        assert fx.session_id() == sid


def deadline(_signal, _frame):
    raise TimeoutError('worker interruption journey exceeded its deadline')


if __name__ == '__main__':
    executable = require_binary(sys.argv)
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(65)
    try:
        journey(executable)
    finally:
        signal.alarm(0)
    print('OK: real team interrupted with steering pending; no recovery replay; fresh launch required approval')
