#!/usr/bin/env python3
"""Linux PTY: steer one real team member, cancel or revoke, and reap while idle."""

import os
from pathlib import Path
import signal
import sys
from threading import Event
import time

from background_fixture import BackgroundFixture, approve_route, calls, has_result, last_user, opt_in, wire_route
from test_background_lifecycle import (WRITER_PIN, READER_PIN, check_users, gate, paired, send,
                               settle, target, wait_call)
from test_background_routes import options, route_schema
from test_swarm_cancel import process_identity, track_children


def exercise(binary, reset):
    start, guide, stop, check = 'Launch a team.', 'Adjust the writer.', 'Cancel team.', 'Check again.'
    first, second, correction = 'Write a title.', 'Read the title.', 'Use short words.'
    provisional, late = 'Tentative title.', 'Late worker response.'
    spawn = ('team-launch', 'swarm_run', dict(background=True, wake=True, agents=[
        dict(agent='developer', prompt=first, model=WRITER_PIN),
        dict(agent='developer', prompt=second, model=READER_PIN)]))
    release, parked = Event(), Event()
    tracked = {}
    handle = None
    saved = reset == '/resume #1'
    seed = 'Keep this saved prompt.'

    def reply(body, _index):
        nonlocal handle
        prompt = last_user(body)
        if saved and prompt == seed:
            return 'Saved first reply.'
        if prompt in (first, second, correction):
            wire_route(body, READER_PIN if prompt == second else WRITER_PIN)
            if prompt == correction:
                check_users(body, first, correction)
                assert [item['content'] for item in body['input'] if item.get('role') == 'assistant'] == [provisional]
            else:
                check_users(body, prompt)
                if prompt == first:
                    gate(release, 'first answer')
                    return provisional
            gate(parked, 'late answer')
            return late
        if prompt == start:
            if not has_result(body, spawn):
                return calls(spawn)
            handle = target(paired(body, spawn), 'team')
            return 'Launch returned.'
        if reset:
            assert prompt == check, body['input']
            if saved:
                check_users(body, seed, check)
                for name in ('spawn_agent', 'swarm_run'):
                    fields = options(body, name)
                    assert 'cwd' in fields and not {'background', 'wake', 'build'} & fields.keys()
            else:
                route_schema(body, advanced=False)
                check_users(body, check)
            assert not has_result(body, spawn)
            return 'Back in legacy mode.'
        assert target(paired(body, spawn), 'team') == handle
        if prompt == guide:
            steer = ('team-guide', 'continue_agent', dict(**handle, member='w01', prompt=correction))
            if not has_result(body, steer):
                return calls(steer)
            row = paired(body, steer)
            assert row['member'] == 'w01' and row['steering'] == 'queued', row
            return 'Steering queued.'
        if prompt == stop:
            cancel = ('team-stop', 'cancel_agent', handle)
            if not has_result(body, cancel):
                return calls(cancel)
            assert paired(body, cancel)['status'] == 'cancelling'
            return 'Stop requested.'
        assert prompt == check, body['input']
        wait = wait_call('team-result', handle)
        if not has_result(body, wait):
            return calls(wait)
        row = paired(body, wait)
        assert row['status'] == 'cancelled' and row['cancelled'] == 2, row
        assert [m['steering_ack'] for m in row['members']] == [1, 0], row
        assert not any(m['output'] for m in row['members']), row
        return 'Cancellation confirmed.'

    with BackgroundFixture(binary, reply) as fx:
        if saved:
            # Seed a different conversation without resetting the advanced
            # launch under test. Switch directly while both workers are live.
            with fx.launch(rows=42, cols=170) as tty:
                opt_in(tty, fx, decision=b'y')
                send(tty, seed)
                settle(tty, 'Saved first reply.')
                send(tty, '/quit')
        with fx.launch(rows=42, cols=170) as tty:
            try:
                if saved:
                    tty.expect('a Advanced')
                    tty.send(b'a')
                    tty.expect_idle()
                    assert fx.posts == 1
                else:
                    opt_in(tty, fx)
                send(tty, start)
                approve_route(tty, fx, spawn[1], spawn[2], 1 + saved, ordered=(WRITER_PIN, READER_PIN))
                settle(tty, 'Launch returned.')
                fx.wait_posts(4 + saved)
                if not reset:
                    send(tty, guide)
                    args = dict(**handle, member='w01', prompt=correction)
                    approve_route(tty, fx, 'continue_agent', args, 5, contains=(WRITER_PIN, 'w01'))
                    settle(tty, 'Steering queued.')
                    assert fx.posts == 6, fx.requests
                    release.set()
                    assert last_user(fx.wait_posts(7)[6]) == correction
                # Force the TERM grace period to expire. Only stop the two
                # PID-pinned children of this fixture's own PTY process.
                track_children(tty.pid, tracked)
                assert len(tracked) == 2, tracked
                for fd in tracked.values():
                    signal.pidfd_send_signal(fd, signal.SIGSTOP)
                send(tty, reset or stop)
                if saved:
                    settle(tty, 'Resumed session #1')
                elif reset:
                    tty.expect_idle()
                else:
                    settle(tty, 'Stop requested.')
                deadline = time.monotonic() + 4
                while any(process_identity(pid) == (tty.pid, start_time) for pid, start_time in tracked):
                    assert time.monotonic() < deadline, 'idle editor did not reap cancelled children'
                    tty.read(.05)
                parked.set()
                release.set()
                send(tty, check)
                settle(tty, 'Back in legacy mode.' if reset else 'Cancellation confirmed.')
                assert fx.posts == (5 + saved if reset else 11), fx.requests
                assert late not in tty.frame.visible_history()
                send(tty, '/quit')
            finally:
                parked.set()
                release.set()
                for fd in tracked.values():
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGCONT)
                    except ProcessLookupError:
                        pass
                    os.close(fd)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_background_team_controls.py /absolute/path/to/term-llm')
    for reset in (None, '/clear', '/resume #1'):
        exercise(sys.argv[1], reset)
    print('OK: targeted team steering, cancellation, idle reaping, /clear and saved-session revocation')
