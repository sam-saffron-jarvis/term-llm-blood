#!/usr/bin/env python3
"""Exercise native team authority, denial, and lifecycle over a synthetic PTY and loopback peer."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading

from teams_fixture import AGENT, PROFILE_TOOLS, STARTUP_PROMPT, TeamsFixture, result, tool, tool_names


PROMPT = b'Check the synthetic delegation controls.\r'
DONE = 'Synthetic delegation controls finished.'
FAMILY = {'spawn_agent', 'wait_agent', 'list_agents', 'cancel_agent', 'continue_agent', 'swarm_run'}
UNGRANTED = {'spawn_script', 'wait_script', 'cancel_script', 'board_read', 'board_post',
             'queue_agent', 'wait_for_jobs', 'memory_write'}
MEMORY = {'memory_recall', 'memory_inspect'}
TEAM = {'agents': [{'agent': 'developer', 'prompt': 'Team copper'},
                   {'agent': 'developer', 'prompt': 'Team zinc'}]}
SINGLE = {'agent_name': 'developer', 'prompt': 'Solo control child', 'wait': 0}
WAIT = 5


@contextmanager
def capture(fx, *flags, **kwargs):
    with fx.launch(*flags, **kwargs) as tty:
        frames = []
        feed = tty.frame.feed

        def record(text):
            frames.append(text)
            feed(text)

        tty.frame.feed = record
        yield tty, frames


def start(fx, tty, answer=b'y'):
    if answer is not None:
        tty.expect(STARTUP_PROMPT, timeout=WAIT)
        assert not fx.requests, fx.requests
        tty.send(answer)
    tty.expect_idle(timeout=WAIT)
    tty.send(PROMPT)


def finish(tty):
    tty.expect(DONE, timeout=WAIT)
    tty.expect_idle(timeout=WAIT)
    tty.send(b'/quit\r')


def approve(fx, tty, name, args, answer):
    tty.expect(f'Allow {name}?', timeout=WAIT)
    tty.expect(json.dumps(args, separators=(',', ':')), timeout=WAIT)
    tty.expect('y/n', timeout=WAIT)
    screen = tty.screen()
    assert 'Arguments:' in screen and 'Scope:' in screen, screen
    exact = ''.join(line[2:] for line in screen.splitlines() if line.startswith('| '))
    assert json.loads(exact) == args, (args, screen)
    count = len(fx.requests)
    # Stale/queued approval cannot start inference behind a visible modal.
    tty.read(.08)
    assert len(fx.requests) == count, fx.requests
    tty.send(answer)


def check_opt_in(binary):
    cases = (
        # Session decline is not inferred from the manifest, and a paste of y is not consent.
        ({}, (), b'\r', set()),
        ({}, (), b'\x1b[200~y\x1b[201~', set()),
        ({}, ('--tools=read_file',), None, {'read_file', 'manage_workspace'}),
        ({'max_swarm_parallel': 0}, (), b'y', MEMORY | {'read_file'}),
        ({'enabled': tuple(n for n in PROFILE_TOOLS if n != 'spawn_script')},
         (), b'y', MEMORY | {'read_file'}),
        ({'preferences': {AGENT: {'tools_disabled': ['wait_agent']}}},
         (), b'y', MEMORY | {'read_file'}),
        ({'preferences': {AGENT: {'tools_enabled': ['read_file', 'memory_recall']}}},
         (), b'y', {'read_file', 'memory_recall'}),
    )
    for kwargs, flags, answer, expected in cases:
        with TeamsFixture(binary, lambda _body, _i: DONE, **kwargs) as fx:
            with capture(fx, *flags) as (tty, frames):
                start(fx, tty, answer)
                finish(tty)
            assert len(fx.requests) == 1, fx.requests
            names = tool_names(fx.requests[0])
            assert expected <= names and not names & (FAMILY | UNGRANTED), (kwargs, flags, names)
            if answer != b'y' or expected == {'read_file', 'memory_recall'}:
                assert names == expected, (kwargs, flags, names)
            if answer is None:
                assert STARTUP_PROMPT not in ''.join(frames), frames


def check_denied(binary):
    def reply(body, i):
        assert FAMILY | MEMORY <= tool_names(body) and not tool_names(body) & UNGRANTED, body
        if i == 0:
            return tool('spawn_agent', 'deny-single', SINGLE)
        if i == 1:
            assert 'denied' in result(body, 'deny-single').lower(), body
            return tool('swarm_run', 'deny-team', TEAM)
        if i == 2:
            assert 'denied' in result(body, 'deny-team').lower(), body
            return tool('list_agents', 'denied-list', {})
        assert i == 3 and json.loads(result(body, 'denied-list')) == [], body
        return DONE

    with TeamsFixture(binary, reply) as fx:
        # Even the outer approval mode cannot suppress per-delegation approval.
        with fx.launch('--approval=auto', cols=180) as tty:
            start(fx, tty)
            approve(fx, tty, 'spawn_agent', SINGLE, b'n')
            approve(fx, tty, 'swarm_run', TEAM, b'\x1b')
            finish(tty)
        assert len(fx.requests) == 4, fx.requests


def check_invalid(binary):
    invalid = (
        ('swarm_run', {'agents': TEAM['agents'][:1]}),
        ('swarm_run', {'agents': TEAM['agents'][:1] * 3}),  # Configured team cap is 2.
        ('swarm_run', {**TEAM, 'parallel': 2}),
        ('swarm_run', {'agents': [TEAM['agents'][0], {**TEAM['agents'][1], 'cwd': '.'}]}),
        ('swarm_run', {'agents': [TEAM['agents'][0], {'agent': 'developer', 'prompt': []}]}),
        ('spawn_agent', {**SINGLE, 'cwd': '.'}),
        ('spawn_agent', {**SINGLE, 'model': 'chatgpt:gpt-6.2-sol-medium'}),
    )

    def reply(body, i):
        assert FAMILY <= tool_names(body), body
        if i:
            content = result(body, f'invalid-{i - 1}')
            assert any(word in content.lower() for word in ('error', 'invalid', 'limit', 'unsupported', 'reject')), content
        if i == len(invalid):
            return DONE
        name, args = invalid[i]
        return tool(name, f'invalid-{i}', args)

    with TeamsFixture(binary, reply, max_swarm_parallel=2) as fx:
        with capture(fx) as (tty, frames):
            start(fx, tty)
            finish(tty)
        display = ''.join(frames)
        assert not any(f'Allow {name}?' in display for name, _ in invalid), display
        assert len(fx.requests) == len(invalid) + 1, fx.requests



def check_duplicate(binary):
    args = '{"agents":[],"agents":' + json.dumps(TEAM['agents']) + '}'

    def reply(body, i):
        if i == 0:
            assert FAMILY <= tool_names(body), body
            return tool('swarm_run', 'duplicate-team', args)
        assert i == 1 and 'duplicate-team' not in json.dumps(body), body
        return DONE

    with TeamsFixture(binary, reply) as fx:
        with capture(fx) as (tty, frames):
            start(fx, tty)
            # The Responses parser rejects duplicate JSON keys before dispatch.
            tty.expect('Invalid ChatGPT tool call', timeout=WAIT)
            tty.expect_idle(timeout=WAIT)
            assert len(fx.requests) == 1, fx.requests
            tty.send(b'Try a fresh synthetic turn.\r')
            finish(tty)
        assert 'Allow swarm_run?' not in ''.join(frames), frames
        assert len(fx.requests) == 2, fx.requests


def check_child_model_ceiling(binary):
    def reply(body, i):
        assert FAMILY <= tool_names(body), body
        if i:
            content = result(body, f'blocked-{i - 1}')
            assert any(word in content.lower() for word in ('denied', 'allowed', 'model', 'policy', 'constraint')), content
        if i == 0:
            return tool('spawn_agent', 'blocked-0', SINGLE)
        if i == 1:
            return tool('swarm_run', 'blocked-1', TEAM)
        assert i == 2, body
        return DONE

    # The current route is allowed by the provider but not by this worker's constraints.
    prefs = {'developer': {'allowed_models': ['ollama:*']}}
    with TeamsFixture(binary, reply, preferences=prefs) as fx:
        with capture(fx) as (tty, frames):
            start(fx, tty)
            finish(tty)
        display = ''.join(frames)
        assert 'Allow swarm_run?' not in display and 'Allow spawn_agent?' not in display, display
        assert len(fx.requests) == 3, fx.requests


def check_cap_and_cancel(binary):
    prompt_a = 'Child quick one'
    prompt_b = 'Child parked two'
    next_a = 'Continue quick one'
    completed_a = 'Initial child output.'
    continued_a = 'Continuing child output.'
    parking, release = threading.Event(), threading.Event()
    spawn_a = {**SINGLE, 'prompt': prompt_a, 'wait': 2}
    spawn_b = {**SINGLE, 'prompt': prompt_b}
    live_id, continuation = {}, {}
    child_requests = []
    parent_step = 0

    def reply(body, _i):
        nonlocal parent_step
        assert body.get('model') == 'gpt-6.2-sol', body
        assert body.get('reasoning', {}).get('effort') == 'medium', body
        names = tool_names(body)
        if not names:
            wire = json.dumps(body)
            if next_a in wire:
                assert prompt_a in wire and completed_a in wire, body
                child_requests.append('continue')
                return continued_a
            if prompt_b in wire:
                child_requests.append('park')
                parking.set()
                assert release.wait(14), 'parked worker was never released'
                return 'Cancelled child peer close.'
            assert prompt_a in wire, body
            child_requests.append('initial')
            return completed_a

        assert FAMILY <= names and not names & UNGRANTED, body
        step = parent_step
        parent_step += 1
        if step == 0:
            return tool('spawn_agent', 'launch-a', spawn_a)
        if step == 1:
            child = json.loads(result(body, 'launch-a'))
            assert child['status'] == 'completed' and completed_a in child['output'], child
            continuation.update(agent_id=child['agent_id'], instructions=next_a, wait=2)
            return tool('spawn_agent', 'launch-b', spawn_b)
        if step == 2:
            child = json.loads(result(body, 'launch-b'))
            assert child['status'] == 'running', child
            live_id.update(agent_id=child['agent_id'])
            assert parking.wait(WAIT), 'approved live child never reached the peer'
            return tool('spawn_agent', 'over-cap-spawn', SINGLE)
        if step == 3:
            assert_limit(result(body, 'over-cap-spawn'))
            return tool('continue_agent', 'over-cap-resume', continuation)
        if step == 4:
            assert_limit(result(body, 'over-cap-resume'))
            return tool('swarm_run', 'busy-team', TEAM)
        if step == 5:
            assert_limit(result(body, 'busy-team'))
            return tool('cancel_agent', 'cancel-b', live_id)
        if step == 6:
            child = json.loads(result(body, 'cancel-b'))
            assert child['status'] == 'cancelled' and child['agent_id'] == live_id['agent_id'], child
            release.set()
            return tool('continue_agent', 'deny-resume', continuation)
        if step == 7:
            assert 'denied' in result(body, 'deny-resume').lower(), body
            return tool('continue_agent', 'approve-resume', continuation)
        assert step == 8, body
        child = json.loads(result(body, 'approve-resume'))
        assert child['status'] == 'completed' and continued_a in child['output'], child
        assert child['agent_id'] == continuation['agent_id'] and child['run_generation'] == 2, child
        return DONE

    with TeamsFixture(binary, reply, max_parallel=1) as fx:
        try:
            with fx.launch(cols=180) as tty:
                start(fx, tty)
                approve(fx, tty, 'spawn_agent', spawn_a, b'y')
                approve(fx, tty, 'spawn_agent', spawn_b, b'y')
                approve(fx, tty, 'continue_agent', continuation, b'n')
                fx.wait_request(9, timeout=WAIT)  # Wait for the replay before approving the same args.
                approve(fx, tty, 'continue_agent', continuation, b'y')
                finish(tty)
        finally:
            release.set()
        assert child_requests == ['initial', 'park', 'continue'], fx.requests
        assert len(fx.requests) == 12, fx.requests


def assert_limit(content):
    assert any(word in content.lower() for word in ('limit', 'parallel', 'busy', 'running', 'live', 'active', 'capacity')), content


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_teams_controls.py /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    check_opt_in(binary)
    check_denied(binary)
    check_invalid(binary)
    check_duplicate(binary)
    check_child_model_ceiling(binary)
    check_cap_and_cancel(binary)
    print('OK: delegation is opt-in and separately approved; malformed, disallowed and over-cap work never launches')
