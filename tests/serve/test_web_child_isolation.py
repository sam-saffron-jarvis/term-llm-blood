#!/usr/bin/env python3
"""Multi-session managed-child isolation: stop scoping, approval scoping, and wait:0 cleanup."""

import json
from pathlib import Path
import sqlite3
import sys
import threading
import time

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish, json_request, text_of, until_prompt
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, last_tool_result, write_provider_config
from test_web_model_switch_first_answer import read_sse_dicts, send_turn


def check_stop_chat_b_preserves_chat_a_child(binary: str):
    """Chat A spawns wait:0 child; Chat B spawns wait:0 child and is stopped mid-reply.
    B's child must stop, A's child must finish and A must collect it."""
    child_a_entered = threading.Event()
    child_a_release = threading.Event()
    child_b_entered = threading.Event()
    child_b_release = threading.Event()
    parent_b_round2 = threading.Event()
    parent_b_release = threading.Event()
    state = {'child_a_id': '', 'child_b_id': ''}

    def handle(body, _idx):
        msgs = body.get('messages', [])
        first_user = msgs[1].get('content', '') if len(msgs) > 1 else ''
        last_user = [m.get('content', '') for m in msgs if m.get('role') == 'user'][-1]
        if 'CHILD_A_TASK' in first_user:
            child_a_entered.set()
            child_a_release.wait(10)
            return 'CHILD_A_DONE_TOKEN'
        if 'CHILD_B_TASK' in first_user:
            child_b_entered.set()
            child_b_release.wait(10)
            return 'CHILD_B_SHOULD_NOT_FINISH'
        if 'PARENT_A_TURN1' in last_user:
            raw = last_tool_result(msgs, 'a_spawn')
            if raw:
                state['child_a_id'] = json.loads(raw)['agent_id']
                return 'PARENT_A_SPAWNED'
            return ('tool', 'a_spawn', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'CHILD_A_TASK',
                'wait': 0,
            })
        if 'PARENT_A_TURN2' in last_user:
            waited = last_tool_result(msgs, 'a_wait')
            if waited:
                assert 'CHILD_A_DONE_TOKEN' in waited, waited
                return 'PARENT_A_COLLECTED'
            return ('tool', 'a_wait', 'wait_agent', {
                'agent_ids': [state['child_a_id']],
                'mode': 'collect',
            })
        if 'PARENT_B_TURN1' in last_user:
            raw = last_tool_result(msgs, 'b_spawn')
            if raw:
                state['child_b_id'] = json.loads(raw)['agent_id']
                # Block in round 2 provider reply (outside web_lifecycle_call) so
                # stopping Chat B must also kill Chat B's wait:0 child!
                parent_b_round2.set()
                parent_b_release.wait(10)
                return 'PARENT_B_SHOULD_BE_CANCELLED'
            return ('tool', 'b_spawn', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'CHILD_B_TASK',
                'wait': 0,
            })
        return 'UNEXPECTED'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        db_path = fx.root / 'sessions.db'
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            # 1. Chat A starts Turn 1, spawns Child A (wait: 0), Turn 1 finishes while Child A runs.
            with send_turn(server, 'PARENT_A_TURN1', agent='developer', token=fx.token) as (_, resp):
                sid_a = resp.headers['X-Session-ID']
                evs_a1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs_a1), evs_a1
            assert state['child_a_id'], state
            assert child_a_entered.wait(8), 'Child A did not start'

            # 2. Chat B starts Turn 1, spawns Child B (wait: 0), then blocks in round 2 provider reply.
            evs_b = []
            holder_b = {}

            def run_b():
                with send_turn(server, 'PARENT_B_TURN1', agent='developer', token=fx.token) as (_, resp):
                    holder_b['sid'] = resp.headers['X-Session-ID']
                    holder_b['rid'] = resp.headers['X-Response-ID']
                    for ev in events(resp):
                        if isinstance(ev, dict) and 'type' in ev:
                            evs_b.append(ev)

            tb = threading.Thread(target=run_b, daemon=True)
            tb.start()
            assert child_b_entered.wait(8), 'Child B did not start'
            assert parent_b_round2.wait(8), 'Parent B did not reach round 2'

            # Stop Chat B while Parent B is waiting for provider reply (not inside web_lifecycle_call).
            json_request(
                server, 'POST', f"/v1/responses/{holder_b['rid']}/cancel",
                payload={}, sid=holder_b['sid'], token=fx.token,
            )
            tb.join(timeout=6)
            assert not tb.is_alive(), 'Chat B did not cancel promptly'
            assert any(e['type'] == 'response.cancelled' for e in evs_b), evs_b

            # 3. Release Child A; Chat A must still be able to collect Child A's completed output!
            child_a_release.set()
            with send_turn(server, 'PARENT_A_TURN2', sid=sid_a, token=fx.token) as (_, resp):
                evs_a2 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs_a2), evs_a2
            assert text_of(evs_a2) == 'PARENT_A_COLLECTED', evs_a2

            # Verify Child B was NOT persisted as completed (it was stopped when Chat B stopped).
            with sqlite3.connect(db_path) as db:
                row = db.execute(
                    'SELECT run_status, wake_suppressed FROM session_agent_runs WHERE child_session_id = ?',
                    (state['child_b_id'],),
                ).fetchone()
            assert row is not None and row[0] != 'completed' and row[1] == 1, ('Child B unexpected state:', row)
        finally:
            child_a_release.set()
            child_b_release.set()
            parent_b_release.set()
            stop_proc(proc, log_file)


def check_child_a_approval_hidden_from_chat_b(binary: str):
    """Chat A's child asks to write a file while Chat B runs a lifecycle turn.
    Chat B must see NO approval prompt, the file must NOT exist, and only after
    Chat A approves must the file be created and collected."""
    child_a_asked = threading.Event()
    state = {'child_a_id': ''}

    def handle(body, _idx):
        msgs = body.get('messages', [])
        first_user = msgs[1].get('content', '') if len(msgs) > 1 else ''
        last_user = [m.get('content', '') for m in msgs if m.get('role') == 'user'][-1]
        if 'CHILD_A_WRITE' in first_user:
            res = last_tool_result(msgs, 'ca_write')
            if res:
                return f'CHILD_A_WROTE:{res}'
            child_a_asked.set()
            return ('tool', 'ca_write', 'write_file', {
                'path': 'approved_by_a.txt',
                'content': 'ONLY_A_APPROVED\n',
            })
        if 'CHILD_B_PLAIN' in first_user:
            time.sleep(0.35)
            return 'CHILD_B_OK'
        if 'PARENT_A_LAUNCH' in last_user:
            raw = last_tool_result(msgs, 'pa_spawn')
            if raw:
                state['child_a_id'] = json.loads(raw)['agent_id']
                return 'PA_LAUNCHED'
            return ('tool', 'pa_spawn', 'spawn_agent', {
                'agent_name': 'developer',
                'prompt': 'CHILD_A_WRITE',
                'wait': 0,
            })
        if 'PARENT_B_RUN' in last_user:
            raw = last_tool_result(msgs, 'pb_spawn')
            if raw:
                assert 'CHILD_B_OK' in raw, raw
                return 'PB_DONE'
            return ('tool', 'pb_spawn', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'CHILD_B_PLAIN',
                'wait': 30,
            })
        if 'PARENT_A_COLLECT' in last_user:
            raw = last_tool_result(msgs, 'pa_wait')
            if raw:
                assert 'CHILD_A_WROTE' in raw, raw
                return 'PA_COLLECTED'
            return ('tool', 'pa_wait', 'wait_agent', {
                'agent_ids': [state['child_a_id']],
                'mode': 'collect',
            })
        return 'UNEXPECTED'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file', 'write_file')) as fx:
        write_provider_config(fx, peer)
        target = fx.workspace / 'approved_by_a.txt'
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--approval', 'prompt', '--no-projects'], auth=True,
        )
        try:
            # 1. Chat A launches Child A (wait: 0); Child A requests write_file approval and blocks.
            with send_turn(server, 'PARENT_A_LAUNCH', agent='developer', token=fx.token) as (_, resp):
                sid_a = resp.headers['X-Session-ID']
                evs_a1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs_a1), evs_a1
            assert child_a_asked.wait(8), 'Child A never requested write_file'
            time.sleep(0.4)
            assert not target.exists(), 'file created before any approval!'

            # 2. Chat B runs its own lifecycle turn (polling web_child_approval for 0.35s).
            # Chat B MUST NOT see Chat A's child's approval prompt, and MUST NOT deny it!
            with send_turn(server, 'PARENT_B_RUN', agent='developer', token=fx.token) as (_, resp):
                evs_b = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs_b), evs_b
            assert text_of(evs_b) == 'PB_DONE', evs_b
            approval_evs_b = [e for e in evs_b if 'approval' in e.get('type', '')]
            assert not approval_evs_b, f'Chat B leaked Chat A child approval: {approval_evs_b}'
            assert not target.exists(), 'file created while Chat B ran!'

            # 3. Chat A now collects Child A -> Chat A receives the approval prompt, approves it, and file is written!
            with send_turn(server, 'PARENT_A_COLLECT', sid=sid_a, token=fx.token) as (_, resp):
                rid_a2 = resp.headers['X-Response-ID']
                stream = events(resp)
                prompt = until_prompt(stream)
                assert prompt.get('is_write') is True, prompt
                assert 'approved_by_a.txt' in prompt.get('path', ''), prompt
                assert not target.exists(), 'file existed before Chat A approved!'
                choices = {item['choice']: item['index'] for item in prompt['options']}
                json_request(
                    server, 'POST', f'/v1/sessions/{sid_a}/approval',
                    payload={'approval_id': prompt['approval_id'], 'response_id': rid_a2,
                             'choice': choices['once'], 'resume_auto': False},
                    sid=sid_a, token=fx.token,
                )
                done = finish(stream, 'response.completed')
            assert text_of(done) == 'PA_COLLECTED', done
            assert target.exists() and target.read_text(encoding='utf-8') == 'ONLY_A_APPROVED\n'
        finally:
            stop_proc(proc, log_file)


def main():
    binary = Path(sys.argv[1]).resolve()
    check_stop_chat_b_preserves_chat_a_child(binary)
    check_child_a_approval_hidden_from_chat_b(binary)
    print('web child isolation ok')


if __name__ == '__main__':
    main()
