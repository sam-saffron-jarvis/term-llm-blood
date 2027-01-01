#!/usr/bin/env python3
"""Linux PTY: lost process and provider refusal must not publish tentative answers."""

import json
import os
from pathlib import Path
import signal
import sys
from threading import Event

from background_fixture import BackgroundFixture, approve_route, calls, has_result, last_user, opt_in, wire_route
from test_readers_worker_results import REFUSAL, refusal_events
from test_background_lifecycle import (SOLO_PIN, gate, paired, send, settle, target, wait_call)
from test_swarm_cancel import track_children


def exercise(binary, kind):
    team = kind == 'team'
    start, check = 'Start the assignment.', 'Collect the terminal receipt.'
    jobs = ['Look at the first question.', 'Look at the next question.'] if team else ['Consider this.']
    args = dict(background=True)
    if team:
        args['agents'] = [dict(agent='developer', prompt=job, model=SOLO_PIN) for job in jobs]
    else:
        args.update(agent_name='developer', prompt=jobs[0], model=SOLO_PIN)
    spawn = ('start', 'swarm_run' if team else 'spawn_agent', args)
    expected = 'interrupted' if kind == 'lost' else 'failed'
    release = Event()
    handle = None

    def reply(body, _index):
        nonlocal handle
        prompt = last_user(body)
        if prompt in jobs:
            wire_route(body, SOLO_PIN)
            gate(release, 'worker reply')
            return refusal_events('mixed' if prompt == jobs[0] else 'stream', False)
        if prompt == start:
            if not has_result(body, spawn):
                return calls(spawn)
            handle = target(paired(body, spawn), 'team' if team else 'agent')
            return 'The handle is available.'
        assert prompt == check, body['input']
        wait = wait_call('collect', handle)
        if not has_result(body, wait):
            return calls(wait)
        receipt = paired(body, wait)
        assert receipt['status'] == expected, receipt
        assert REFUSAL not in json.dumps(body) and 'tentative answer' not in json.dumps(body), receipt
        for row in receipt['members'] if team else [receipt]:
            assert not row['output'] and row['status'] == expected, row
            if kind != 'lost':
                assert row['error'] == 'provider refused', row
        return 'Chat remains usable.'

    with BackgroundFixture(binary, reply) as fx:
        with fx.launch(rows=42, cols=170) as tty:
            try:
                opt_in(tty, fx)
                send(tty, start)
                approve_route(tty, fx, spawn[1], args, 1, contains=(SOLO_PIN,))
                settle(tty, 'The handle is available.')
                fx.wait_posts(2 + len(jobs))
                if kind == 'lost':
                    tracked = {}
                    track_children(tty.pid, tracked)
                    try:
                        fd, = tracked.values()
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    finally:
                        for fd in tracked.values():
                            os.close(fd)
                else:
                    release.set()
                notice = f"Background {handle['handle']} (generation 1) {expected}."
                settle(tty, notice)
                release.set()
                send(tty, check)
                settle(tty, 'Chat remains usable.')
                assert tty.screen().count(notice) == 1
                assert fx.posts == 4 + len(jobs), fx.requests
                send(tty, '/quit')
            finally:
                release.set()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_background_worker_results.py /absolute/path/to/term-llm')
    for kind in ('lost', 'solo', 'team'):
        exercise(sys.argv[1], kind)
    print('OK: lost solo process, refused solo/team workers, one notice without replay')
