#!/usr/bin/env python3
"""Drive live steering and in-session recovery through the real chat PTY.

Usage: python3 -B tests/agents/test_background_recovery.py /absolute/path/to/term-llm
Each scenario uses a fresh home and an event-gated loopback Responses peer.
"""

from collections import Counter
import json
from pathlib import Path
import re
import signal
import sys
from threading import Event

from background_fixture import (BackgroundFixture, approve_route, calls, has_result, last_user,
                        opt_in, replay, wire_route)


ROUTE = 'chatgpt:gpt-6.2-sol-medium'
PARKED = 'Background worker acknowledged.'
WORKSPACE = 'repo'
PATH = 'evidence.txt'
EVIDENCE = 'Native file receipt ID-48a1'


def users(body):
    return [item['content'] for item in body['input'] if item.get('role') == 'user']


def pairing(body):
    """Require each replayed function call and its result in the right order."""
    pending = Counter()
    seen = set()
    for item in body['input']:
        kind = item.get('type')
        if kind == 'function_call':
            key = item['call_id']
            assert key not in seen, ('duplicate call', key, body['input'])
            seen.add(key)
            pending[key] += 1
        elif kind == 'function_call_output':
            key = item['call_id']
            assert pending.pop(key, 0) == 1, ('orphan/duplicate result', key, body['input'])
    assert not pending, ('missing tool results', pending, body['input'])


def send(tty, text):
    tty.send((text + '\r').encode())


def launch(task, *, wake=False):
    args = dict(agent_name='developer', prompt=task, background=True, model=ROUTE, cwd=WORKSPACE)
    if wake:
        args['wake'] = True
    return ('recovery-launch', 'spawn_agent', args)


def read_call(key):
    return (key, 'read_file', dict(path=PATH, start_line=1, end_line=1))


def row(body, spec):
    value = json.loads(replay(body, spec))
    assert isinstance(value, dict), value
    return value


def state(value, expected, *, handle=None, generation=1):
    assert value['status'] in expected, value
    assert type(value['generation']) is int and value['generation'] == generation, value
    assert re.fullmatch(r'agent-[1-9]\d*', value['handle']), value
    if handle is not None:
        assert value['handle'] == handle, value
    return value['handle']


def stale(body, spec):
    out = replay(body, spec)
    assert 'stale background agent generation' in out.lower(), out


def reached(event, label, timeout=6):
    assert event.wait(timeout), f'no {label} at local Responses peer'


def setup(fixture, tty, question, spawn):
    workspace = fixture.cwd / WORKSPACE
    workspace.mkdir()
    (workspace / PATH).write_text(EVIDENCE + '\n', encoding='utf-8')
    opt_in(tty, fixture)
    send(tty, question)
    approve_route(tty, fixture, spawn[1], spawn[2], expected_posts=1)
    tty.expect(PARKED, timeout=6)
    tty.expect_idle(timeout=4)


def steering(binary):
    question = 'Start a worker, but keep chat usable.'
    task = 'Inspect synthetic evidence for the steering scenario.'
    guide = 'Queue the new direction for the running worker.'
    direction = 'Steering marker ID-c79f: preserve the completed read.'
    queued = 'Steering reached the queue.'
    stop = 'Cancel the parked worker and collect its status.'
    stopped = 'Cancellation has settled.'
    verify = 'Check that cancelled work did not wake the parent.'
    done = 'Chat remains usable after cancellation.'
    late = 'Late worker output must never be delivered ID-945b.'
    spawn = launch(task)
    read = read_call('steer-child-read')
    initial, first_reply, next_round, late_reply, late_attempt = (Event() for _ in range(5))
    handle = None
    controls = {}
    count = Counter()

    def reply(body, _index):
        nonlocal handle
        wire_route(body, ROUTE)
        pairing(body)
        if task in users(body):
            if not has_result(body, read):
                count['first worker POST'] += 1
                assert count['first worker POST'] == 1, 'in-flight request was restarted'
                assert direction not in json.dumps(body['input']), body['input']
                initial.set()
                reached(first_reply, 'first release', timeout=18)
                return calls(read)
            count['paired worker POST'] += 1
            assert count['paired worker POST'] == 1, 'worker replay after steering/cancel'
            assert EVIDENCE in replay(body, read), body['input']
            assert json.dumps(body['input']).count(direction) == 1, body['input']
            next_round.set()
            reached(late_reply, 'late release', timeout=18)
            late_attempt.set()
            return late

        prompt = last_user(body)
        assert late not in json.dumps(body['input']), 'cancelled generation leaked late text'
        if prompt == question:
            if not has_result(body, spawn):
                return calls(spawn)
            handle = state(row(body, spawn), {'running', 'queued'})
            identity = dict(handle=handle, generation=1)
            controls.update(
                steer=('steer-live', 'continue_agent', dict(identity, prompt=direction)),
                cancel=('cancel-live', 'cancel_agent', identity),
                wait=('wait-cancel', 'wait_agent', dict(identity, wait=3)))
            return PARKED
        if prompt == guide:
            spec = controls['steer']
            if not has_result(body, spec):
                return calls(spec)
            state(row(body, spec), {'running', 'queued'}, handle=handle)
            assert not first_reply.is_set() and not next_round.is_set()
            return queued
        if prompt == stop:
            cancel, wait = controls['cancel'], controls['wait']
            if not has_result(body, cancel):
                return calls(cancel)
            state(row(body, cancel), {'cancelling', 'cancelled'}, handle=handle)
            if not has_result(body, wait):
                return calls(wait)
            final = row(body, wait)
            state(final, {'cancelled'}, handle=handle)
            assert not final.get('output'), final
            assert not late_reply.is_set(), 'cancel waited for completion rather than stopping work'
            return stopped
        assert prompt == verify, ('unsolicited parent POST', body['input'])
        assert users(body) == [question, guide, stop, verify], ('phantom user turn', body['input'])
        return done

    with BackgroundFixture(binary, reply) as fixture:
        try:
            with fixture.launch(rows=40, cols=160) as tty:
                setup(fixture, tty, question, spawn)
                reached(initial, 'parked worker')
                send(tty, guide)
                approve_route(tty, fixture, 'continue_agent', controls['steer'][2], expected_posts=4)
                tty.expect(queued, timeout=6)
                tty.expect_idle(timeout=4)
                assert fixture.posts == 5, (fixture.posts, fixture.requests)
                first_reply.set()
                reached(next_round, 'paired worker round with steering')
                send(tty, stop)
                tty.expect(stopped, timeout=8)
                tty.expect_idle(timeout=4)
                late_reply.set()
                reached(late_attempt, 'late provider reply after cancellation')
                send(tty, verify)
                tty.expect(done, timeout=5)
                tty.expect_idle(timeout=4)
                assert late not in tty.frame.visible_history()
                assert fixture.posts == 10, (fixture.posts, fixture.requests)
                send(tty, '/quit')
        finally:
            first_reply.set()
            late_reply.set()


def recovery(binary):
    question = 'Run a worker and wake me if it loses its connection.'
    task = 'Read once, then await the transport-loss simulation.'
    draft = 'Recover the interrupted worker without repeating its work.'
    resume = 'Start the explicit recovery generation, not the old read.'
    stale_prompt = 'This stale instruction must never reach a worker ID-d8e0.'
    followup = 'Interrupt notice received once.'
    renewed = 'A fresh recovery generation is running.'
    verify = 'Verify that the fresh generation can finish normally.'
    done = 'Recovered chat and worker are ready.'
    worker_done = 'Recovery worker completed ID-e621.'
    partial = 'Uncommitted worker fragment ID-744d.'
    spawn = launch(task, wake=True)
    read = read_call('interrupt-child-read')
    read_paired, lose_link, recovered, release_recovered = (Event() for _ in range(4))
    wake_count = Counter()
    count = Counter()
    controls = {}
    handle = None

    def notice():
        return f'Background {handle} (generation 1) interrupted.'

    def reply(body, _index):
        nonlocal handle
        wire_route(body, ROUTE)
        pairing(body)
        prompts = users(body)
        if resume in prompts:
            count['recovered worker POST'] += 1
            assert count['recovered worker POST'] == 1, 'recovery work was relaunched'
            assert stale_prompt not in json.dumps(body['input']), body['input']
            assert partial not in json.dumps(body['input']), body['input']
            recovered.set()
            reached(release_recovered, 'recovery release', timeout=18)
            return worker_done
        if task in prompts:
            if not has_result(body, read):
                count['original worker POST'] += 1
                assert count['original worker POST'] == 1, 'original assignment was replayed'
                return calls(read)
            count['read receipt POST'] += 1
            assert count['read receipt POST'] == 1, 'lost provider round was retried'
            assert EVIDENCE in replay(body, read), body['input']
            read_paired.set()
            reached(lose_link, 'transport-loss trigger', timeout=18)
            # The HTTP body ends without a terminal Responses event, after
            # a valid delta; this is not a provider/model rejection.
            return [dict(type='response.output_text.delta', delta=partial)]

        prompt = last_user(body)
        if prompt == question:
            event = [item for item in body['input'] if item.get('role') == 'developer'
                     and item.get('content') == notice()]
            if event:
                wake_count['interrupted'] += 1
                assert wake_count['interrupted'] == 1, 'duplicate automatic parent pass'
                assert prompts == [question], ('wake injected a user turn', body['input'])
                state(row(body, spawn), {'running', 'queued'}, handle=handle)
                return followup
            if not has_result(body, spawn):
                assert handle is None, ('unexpected repeat parent pass', body['input'])
                return calls(spawn)
            assert handle is None, ('unexpected repeated launch replay', body['input'])
            handle = state(row(body, spawn), {'running', 'queued'})
            old = dict(handle=handle, generation=1)
            new = dict(handle=handle, generation=2)
            controls.update(
                interrupted=('wait-interrupted', 'wait_agent', old),
                resume=('resume-interrupted', 'continue_agent', dict(old, prompt=resume)),
                stale_cancel=('stale-cancel', 'cancel_agent', old),
                stale_steer=('stale-continue', 'continue_agent', dict(old, prompt=stale_prompt)),
                running=('wait-recovered-running', 'wait_agent', new),
                finished=('wait-recovered-done', 'wait_agent', dict(new, wait=3)))
            return PARKED
        if prompt == draft:
            assert prompts == [question, draft], ('draft lost, repeated or replaced', body['input'])
            wait, cont, old_cancel, old_continue, running = (
                controls[key] for key in ('interrupted', 'resume', 'stale_cancel', 'stale_steer', 'running'))
            if not has_result(body, wait):
                return calls(wait)
            lost = row(body, wait)
            state(lost, {'interrupted'}, handle=handle)
            assert partial not in (lost.get('output') or ''), lost
            if not has_result(body, cont):
                return calls(cont)
            state(row(body, cont), {'running', 'queued'}, handle=handle, generation=2)
            if not has_result(body, old_cancel):
                reached(recovered, 'new recovery generation')
                return calls(old_cancel)
            stale(body, old_cancel)
            if not has_result(body, old_continue):
                return calls(old_continue)
            stale(body, old_continue)
            if not has_result(body, running):
                return calls(running)
            state(row(body, running), {'running'}, handle=handle, generation=2)
            assert not release_recovered.is_set()
            return renewed
        assert prompt == verify, ('unsolicited parent POST', body['input'])
        assert prompts == [question, draft, verify], ('phantom user turn', body['input'])
        final = controls['finished']
        if not has_result(body, final):
            # Finish only once the parent is busy with the explicit collect
            # turn; that wait owns the second generation's receipt.
            release_recovered.set()
            return calls(final)
        completed = row(body, final)
        state(completed, {'completed'}, handle=handle, generation=2)
        assert completed['output'].strip() == worker_done, completed
        return done

    with BackgroundFixture(binary, reply) as fixture:
        try:
            with fixture.launch(rows=40, cols=160) as tty:
                setup(fixture, tty, question, spawn)
                reached(read_paired, 'worker read result on wire')
                tty.send(draft.encode())
                tty.expect(draft, timeout=4)
                lose_link.set()
                tty.expect(notice(), timeout=8)
                tty.expect(followup, timeout=6)
                tty.expect_idle(timeout=4)
                assert draft in tty.screen(), 'automatic wake erased the unsent draft'
                assert not any(draft in users(body) for body in fixture.requests), 'draft was submitted by wake'
                assert fixture.posts == 5 and wake_count['interrupted'] == 1, fixture.requests
                tty.send(b'\r')
                approve_route(tty, fixture, 'continue_agent', controls['resume'][2], expected_posts=7)
                tty.expect(renewed, timeout=8)
                tty.expect_idle(timeout=4)
                send(tty, verify)
                tty.expect(done, timeout=6)
                tty.expect_idle(timeout=4)
                assert fixture.posts == 14 and wake_count['interrupted'] == 1, fixture.requests
                send(tty, '/quit')
        finally:
            lose_link.set()
            release_recovered.set()


def deadline(_signum, _frame):
    raise TimeoutError('background steering/recovery acceptance exceeded its 70-second deadline')


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(70)
    try:
        binary = Path(sys.argv[1]).resolve(strict=True)
        steering(binary)
        recovery(binary)
    finally:
        signal.alarm(0)
    print('Background PTY steering, cancellation, and interrupted recovery passed')


if __name__ == '__main__':
    main()
