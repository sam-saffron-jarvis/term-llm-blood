#!/usr/bin/env python3
"""Live executable checks for browser delegation consent and failure lifecycle.

Use the same parent-read/spawn sequence on success and failure, changing only
an operator decision, worker availability, or the streaming loopback peer.
The sibling Chromium script covers the browser projection of these endpoints.
"""

import json
from pathlib import Path
import signal
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import READ_FILE, READ_ID, receipt, tool_names
from web_delegation_fixture import (CHILD_AGENT, CHILD_ARGS, CHILD_MODEL, CHILD_READ_ID, PARENT_MODEL,
                          SPAWN_ID, SPAWN_PROMPT, Fixture)
from test_web_agent_controls import PROMPT, events, finish, json_request, start, text_of, until_prompt


START = 'response.tool_exec.start'
END = 'response.tool_exec.end'
PROGRESS = 'response.tool_exec.progress'
IN_OPEN = 0x20


def record(response, observed):
    for event in events(response):
        if isinstance(event, dict):
            observed.append(event)
        yield event


def consent(server, sid, rid, prompt, *, allow, repeat=False, outcome=None):
    assert prompt['is_write'] is False and not prompt.get('resume_auto_available'), prompt
    choice = {option['choice']: option['index'] for option in prompt['options']}
    assert len(prompt['options']) == 2 and set(choice) == {'once', 'deny'}, choice
    path = f'/v1/sessions/{sid}/approval'
    auth = dict(sid=sid, token=server.token)
    body = {'response_id': rid, 'approval_id': prompt['approval_id'],
            'choice': choice['once' if allow else 'deny'], 'resume_auto': False}
    if not repeat:
        state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', **auth)
        assert state['active_response_id'] == rid, state
        pending = state.get('pending_approvals') or []
        assert [item['approval_id'] for item in pending] == [prompt['approval_id']], state
        if prompt.get('agent'):
            # Resume-auto and a mismatched response cannot pre-authorize the worker/read.
            json_request(server, 'POST', path, status=400, payload={**body, 'resume_auto': True}, **auth)
            json_request(server, 'POST', path, status=409,
                         payload={**body, 'response_id': 'resp_other'}, **auth)
            json_request(server, 'POST', path, status=409,
                         payload={k: v for k, v in body.items() if k != 'response_id'}, **auth)
    else:
        # Replaying affirmative consent after denial/termination cannot run anything.
        body['choice'] = choice['once']
    ack = json_request(server, 'POST', path, payload=body, **auth)
    assert ack['status'] == ('already_resolved' if repeat else 'ok'), ack
    assert ack['outcome'] == (outcome or ('accepted' if allow else 'denied')), ack


def assert_idle(server, sid, rid, terminal):
    auth = dict(sid=sid, token=server.token)
    run = json_request(server, 'GET', f'/v1/responses/{rid}', **auth)
    assert run['id'] == rid and run['status'] == terminal, run
    if terminal != 'completed':
        # A failed/cancelled first turn has no committed session. Its immutable
        # terminal response snapshot remains available but must not retain a prompt.
        json_request(server, 'GET', f'/v1/sessions/{sid}/state', status=404, **auth)
        assert not run.get('events'), run
        return
    state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', **auth)
    assert not state['active_run'] and not state.get('active_response_id'), state
    assert not state.get('pending_approval') and not state.get('pending_approvals'), state


def test_scenario(binary, scenario, *, pending_timeout=False):
    success, cancelled = scenario == 'success', scenario == 'cancel'
    launched = scenario not in {'deny_spawn', 'unavailable'}
    reaches_child_read = pending_timeout or scenario in {'success', 'deny_read'}
    with Fixture(scenario=scenario, timeout=3 if pending_timeout else None) as fx, fx.serve(binary) as server:
        observed = []
        before = (fx.read_path.read_bytes(), fx.child_path.read_bytes())
        with watch_effect(fx.read_path, opens=True) as parent_hits, \
                watch_effect(fx.child_path, opens=True) as child_hits:
            with start(server, SPAWN_PROMPT, agent=fx.agent, token=fx.token) as (_, response):
                sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert sid and rid
                stream = record(response, observed)
                parent = until_prompt(stream)
                assert Path(parent['path']) == fx.read_path, parent
                assert fx.posts == 1 and not parent_hits() and not child_hits(), 'read before consent'
                consent(server, sid, rid, parent, allow=True)

                if scenario != 'unavailable':
                    spawn = until_prompt(stream)
                    assert spawn['operation'] == 'spawn_agent' and spawn['agent'] == CHILD_AGENT, spawn
                    assert CHILD_MODEL in spawn['body'] and str(fx.workspace) in spawn['body'], spawn
                    assert fx.posts == 2 and not child_hits(), 'child dispatched before consent'
                    assert not any(e['type'] == PROGRESS for e in observed), 'child activity before consent'
                    consent(server, sid, rid, spawn, allow=launched)

                if reaches_child_read:
                    if pending_timeout:
                        fx.release_child()
                    child = until_prompt(stream)
                    assert child['operation'] == 'read_file' and child['agent'] == CHILD_AGENT, child
                    assert Path(child['path']) == fx.child_path, child
                    assert child['approval_id'] not in {parent['approval_id'], spawn['approval_id']}, child
                    assert fx.posts == 3 and not child_hits(), 'child file opened before consent'
                    # A previously accepted spawn decision cannot unlock the separate child read.
                    consent(server, sid, rid, spawn, allow=True, repeat=True)
                    assert fx.posts == 3 and not child_hits(), 'spawn replay released child read'
                    if not pending_timeout:
                        consent(server, sid, rid, child, allow=success)
                    # When testing expiry, leave the real read pending without deciding.
                elif cancelled:
                    fx.assert_child_connected()
                    assert fx.posts == 3 and not child_hits(), 'cancel did not intercept active child inference'
                    auth = dict(sid=sid, token=fx.token)
                    run = f'/v1/responses/{rid}'
                    active = json_request(server, 'GET', run, **auth)
                    assert active['status'] == 'in_progress', active
                    ack = json_request(server, 'POST', run + '/cancel', payload={}, **auth)
                    assert ack['id'] == rid and ack['status'] == 'cancelling', ack
                    # EOF while the fixture is still holding its reply proves actual transport cancellation.
                    fx.assert_child_disconnected()

                terminal = 'cancelled' if cancelled else 'completed'
                finish(stream, f'response.{terminal}')
                if scenario == 'timeout' and not pending_timeout:
                    fx.assert_child_disconnected()

            assert_idle(server, sid, rid, terminal)
            consent(server, sid, rid, parent, allow=True, repeat=True)
            if scenario != 'unavailable':
                consent(server, sid, rid, spawn, allow=launched, repeat=True)
            if reaches_child_read:
                consent(server, sid, rid, child, allow=success, repeat=True,
                        outcome='expired' if pending_timeout else None)

            assert parent_hits() == [IN_OPEN], 'parent must open its own file exactly once and never write it'
            assert child_hits() == ([IN_OPEN] if success else []), 'unexpected child file open/write count'

        assert (fx.read_path.read_bytes(), fx.child_path.read_bytes()) == before, 'read scope changed file contents'
        assert len([e for e in observed if e['type'] == PROMPT]) == 1 + (scenario != 'unavailable') + reaches_child_read
        requests = fx.requests
        models = [PARENT_MODEL, PARENT_MODEL]
        if launched:
            models += [CHILD_MODEL] * (2 if success else 1)
        if not cancelled:
            models.append(PARENT_MODEL)
        assert [body['model'] for body in requests] == models, ('unexpected inference count/order', scenario)
        assert fx.read_value in receipt(requests[1]['messages'], READ_ID, 'read_file', {'path': READ_FILE})
        assert all(tool_names(body) <= {'read_file', 'glob', 'grep'}
                   for body in requests if body['model'] == CHILD_MODEL), 'child acquired unapproved capabilities'
        starts = [e for e in observed if e['type'] == START and e['tool_name'] == 'spawn_agent']
        began, = starts
        assert began['call_id'] == SPAWN_ID, began
        ends = [e for e in observed if e['type'] == END and e['call_id'] == SPAWN_ID]
        end, = ends
        assert end['success'] is success, end
        if cancelled:
            assert text_of(observed) == '', 'child partial output escaped into parent answer'
        else:
            spawn_result = json.loads(receipt(requests[-1]['messages'], SPAWN_ID, 'spawn_agent', fx.spawn_args))
            expected = {'success': 'completed', 'deny_spawn': 'denied', 'unavailable': 'rejected'}
            assert spawn_result['status'] == expected.get(scenario, 'failed'), spawn_result
            assert text_of(observed) == fx.spawn_answer, scenario
            if success:
                child_result = receipt(requests[-2]['messages'], CHILD_READ_ID, 'read_file', CHILD_ARGS)
                assert child_result.strip() == f'2: {fx.child_value}', 'incorrect scoped read receipt'
                assert fx.child_value in spawn_result['output'] and fx.child_value in text_of(observed)
            else:
                assert not spawn_result.get('output'), 'failed spawn has a successful output'
        if not success:
            assert fx.child_value not in json.dumps(requests) and fx.child_value not in json.dumps(observed)
            assert all(e.get('success') is False or e['call_id'] == READ_ID
                       for e in observed if e['type'] == END), 'unexecuted read/worker marked successful'
        progress = [e for e in observed if e['type'] == PROGRESS]
        if launched:
            assert all(e['call_id'] == SPAWN_ID for e in progress), progress
            assert any(e['state'] == 'running' for e in progress), progress
            assert progress[-1]['state'] == ('completed' if success else 'cancelled' if cancelled else 'failed')
            assert progress[-1]['calls_active'] == 0, progress[-1]
        else:
            assert not progress, 'activity for a worker that never ran'
        fx.assert_clean()


def test_no_spawn(binary):
    """style installed owner may read, but a forced spawn gains no authority."""
    with Fixture(prior=True) as fx, fx.serve(binary) as server:
        with watch_effect(fx.read_path, opens=True) as read_hits, \
                watch_effect(fx.child_path, opens=True) as denied_hits:
            with start(server, SPAWN_PROMPT, agent=fx.agent, token=fx.token) as (_, response):
                sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                stream = events(response)
                parent = until_prompt(stream)
                assert fx.posts == 1 and not read_hits() and not denied_hits()
                consent(server, sid, rid, parent, allow=True)
                observed = finish(stream, 'response.failed')
            assert_idle(server, sid, rid, 'failed')
            assert not any(e['type'] in {PROMPT, PROGRESS} or e.get('tool_name') == 'spawn_agent'
                           for e in observed), observed
            assert not text_of(observed) and fx.posts == 2
            assert read_hits() == [IN_OPEN] and not denied_hits()
        fx.assert_clean()


def deadline(*_):
    raise TimeoutError('delegation lifecycle controls exceeded their wall-time budget')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/blood-executable')
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(80)
    test_no_spawn(sys.argv[1])
    for case in ('success', 'deny_spawn', 'deny_read', 'cancel', 'provider_error', 'unavailable', 'timeout'):
        test_scenario(sys.argv[1], case)
    test_scenario(sys.argv[1], 'timeout', pending_timeout=True)
    signal.alarm(0)
    print('Delegation controls: success, deny spawn, deny read, active cancel, provider error, unavailable, active and pending timeout, no spawn')
