#!/usr/bin/env python3
"""PTY regressions: completion input ownership, pending generations, full team output."""

import json
import os
from pathlib import Path
import sys
from threading import Event
import time

from background_fixture import BackgroundFixture, approve_route, calls, has_result, last_user, opt_in, replay
from test_background_lifecycle import (SOLO_PIN, check_users, completion_label, gate, paired, send,
                               settle, target, wait_call)
from test_swarm_cancel import process_identity, track_children


START = 'Launch and wake this chat.'
WORK = 'Background assignment.'
SOLO = ('launch', 'spawn_agent', dict(agent_name='developer', prompt=WORK, model=SOLO_PIN,
                                     background=True, wake=True))
LAUNCHED = 'Launch acknowledged.'
WOKE = 'Received one automatic completion.'
DONE = 'Ready for more work.'


def wake_receipt(body, handle):
    messages = body['input']
    marker = completion_label(handle)
    indexes = [i for i, msg in enumerate(messages)
               if msg.get('role') == 'developer' and msg['content'] == marker]
    if not indexes:
        return None
    index, = indexes
    assert messages[index + 1]['role'] == 'assistant'
    return json.loads(messages[index + 1]['content'])


def launch(tty, fx, spec=SOLO):
    opt_in(tty, fx)
    send(tty, START)
    approve_route(tty, fx, spec[1], spec[2], 1, contains=(SOLO_PIN,))


def slow_paste(binary, *, modal=False):
    finish, waking, answer = Event(), Event(), Event()
    another = ('second-launch', 'spawn_agent', dict(SOLO[2], prompt='Must not be approved by paste.'))
    draft = 'Before pasted first\ny second after'

    def reply(body, _index):
        if last_user(body) == WORK:
            gate(finish, 'solo completion')
            return 'Completed assignment.'
        if last_user(body) == draft:
            check_users(body, START, draft)
            return DONE
        check_users(body, START)
        if not has_result(body, SOLO):
            return calls(SOLO)
        handle = target(paired(body, SOLO), 'agent')
        if wake_receipt(body, handle) is None:
            return LAUNCHED
        if modal and has_result(body, another):
            assert replay(body, another) == 'Tool call denied by user'
            return WOKE
        assert not waking.is_set(), 'duplicate wake'
        waking.set()
        gate(answer, 'wake response')
        return calls(another) if modal else WOKE

    with BackgroundFixture(binary, reply) as fx:
        with fx.launch(rows=42, cols=170) as tty:
            try:
                launch(tty, fx)
                settle(tty, LAUNCHED)
                tty.send(b'Before  after' + b'\x1b[D' * 6)
                tty.expect('Before  after')
                finish.set()
                assert waking.wait(6)
                tty.send(b'\x1b[200~pasted first\r')
                # Stall past UI_PASTE_WAIT_NS, then finish the HTTP response
                # first. The incomplete frame must belong to the same editor.
                deadline = time.monotonic() + 1.4
                while time.monotonic() < deadline:
                    tty.read(.05)
                    assert not tty.eof, 'chat exited during a stalled wake paste'
                answer.set()
                if modal:
                    # A tool response is ready, but the pending suffix starts
                    # with the approval key. It still belongs to the editor.
                    deadline = time.monotonic() + .4
                    while time.monotonic() < deadline:
                        tty.read(.05)
                        assert 'Allow spawn_agent?' not in tty.screen()
                else:
                    settle(tty, WOKE)
                tty.send(b'y second\x1b[201~')
                if modal:
                    approve_route(tty, fx, another[1], another[2], 4, decision=b'n')
                    settle(tty, WOKE)
                tty.expect('y second after')
                assert fx.posts == 4 + modal
                tty.send(b'\r')
                settle(tty, DONE)
                assert fx.posts == 5 + modal
                send(tty, '/quit')
            finally:
                finish.set()
                answer.set()


def pending_generation(binary):
    finish, parent, proceed = Event(), Event(), Event()
    output = 'First generation terminal output.'
    advance = 'Start a second generation.'
    check = 'Collect the first generation.'
    woke = Event()

    def reply(body, _index):
        if last_user(body) == WORK:
            gate(finish, 'first worker completion')
            return output
        if not has_result(body, SOLO):
            return calls(SOLO)
        handle = target(paired(body, SOLO), 'agent')
        resume = ('too-early', 'continue_agent', dict(**handle, prompt=advance))
        if last_user(body) == check:
            wait = wait_call('still-current', handle)
            if not has_result(body, wait):
                return calls(wait)
            assert paired(body, wait)['output'] == output
            return DONE
        check_users(body, START)
        event = wake_receipt(body, handle)
        if event:
            assert event['output'] == output and not woke.is_set()
            woke.set()
            return WOKE
        if not has_result(body, resume):
            parent.set()
            gate(proceed, 'continue before idle')
            return calls(resume)
        result = replay(body, resume)
        assert result.startswith('Tool error:') and 'wait_agent' in result, result
        return LAUNCHED

    with BackgroundFixture(binary, reply) as fx:
        with fx.launch(rows=42, cols=170) as tty:
            tracked = {}
            try:
                launch(tty, fx)
                fx.wait_posts(3)
                assert parent.wait(5)
                track_children(tty.pid, tracked)
                (pid, start), = tracked
                finish.set()
                deadline = time.monotonic() + 4
                while process_identity(pid) == (tty.pid, start):
                    assert time.monotonic() < deadline, 'solo did not finish during parent turn'
                    tty.read(.05)
                proceed.set()
                settle(tty, WOKE)
                assert woke.is_set() and 'Allow continue_agent?' not in tty.frame.visible_history()
                send(tty, check)
                settle(tty, DONE)
                assert fx.posts == 7
                send(tty, '/quit')
            finally:
                finish.set()
                proceed.set()
                for fd in tracked.values():
                    os.close(fd)


def escaped_team(binary, *, maximum=False):
    release, woke = Event(), Event()
    jobs = [f'Write sample {n}.' for n in range(8)]
    outputs = [str(n) + ('\\"' * 4095) + '!' for n in range(8)]
    if maximum:
        # Six bytes per character in the receipt and seven in the nested wake.
        outputs = [str(n) + ('\x01' * 8190) + '!' for n in range(8)]
    assert all(len(text.encode()) == 8192 for text in outputs)
    team = ('large', 'swarm_run', dict(background=True, wake=True, agents=[
        dict(agent='developer', prompt=job, model=SOLO_PIN) for job in jobs]))
    check = 'Collect all eight outputs.'

    def verify(receipt):
        assert receipt['status'] == 'completed' and receipt['completed'] == 8
        rows = receipt['members']
        assert [m['output'] for m in rows] == outputs, [(m['id'], len(m['output']), m['error']) for m in rows]
        assert not any(m['error'] for m in rows)

    def reply(body, _index):
        prompt = last_user(body)
        if prompt in jobs:
            gate(release, 'all workers started')
            return outputs[jobs.index(prompt)]
        if not has_result(body, team):
            return calls(team)
        handle = target(paired(body, team), 'team')
        if prompt == check:
            wait = wait_call('full-receipt', handle)
            if not has_result(body, wait):
                return calls(wait)
            verify(paired(body, wait))
            return DONE
        check_users(body, START)
        event = wake_receipt(body, handle)
        if event is None:
            return LAUNCHED
        assert not woke.is_set()
        verify(event)
        woke.set()
        return WOKE

    with BackgroundFixture(binary, reply) as fx:
        with fx.launch(rows=56, cols=190) as tty:
            try:
                launch(tty, fx, team)
                settle(tty, LAUNCHED)
                fx.wait_posts(10)
                release.set()
                settle(tty, WOKE)
                assert woke.is_set()
                send(tty, check)
                settle(tty, DONE)
                assert fx.posts == 13
                send(tty, '/quit')
            finally:
                release.set()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_background_delivery.py /absolute/path/to/term-llm')
    for scenario in (slow_paste, pending_generation, escaped_team):
        scenario(sys.argv[1])
        print(f'OK: {scenario.__name__}')
    slow_paste(sys.argv[1], modal=True)
    print('OK: pasted approval key stays in the composer')
    escaped_team(sys.argv[1], maximum=True)
    print('OK: maximally escaped 8 x 8 KiB wake and collection')
