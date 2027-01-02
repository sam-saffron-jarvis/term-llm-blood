#!/usr/bin/env python3
"""Web steering, interrupt, cancel, stop, and restart persistence tests.
Runs against both Blood and Go binaries."""

import http.client
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn


def req_steering(method: str, url: str, token: str, *, sid: str = '', payload=None):
    data = None
    headers = {
        'Authorization': f'Bearer {token}',
        'X-Term-LLM-Steering-Protocol': '1',
    }
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else {}, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = raw
        return exc.code, body, dict(exc.headers)


def send_stream_async(url: str, sid: str, token: str, text: str, prev_rid: str, out: dict):
    body = {'input': text, 'stream': True}
    if prev_rid:
        body['previous_response_id'] = prev_rid
    req = urllib.request.Request(
        f'{url}/v1/responses',
        data=json.dumps(body).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'X-Term-LLM-Session-ID': sid,
            'X-Term-LLM-Steering-Protocol': '1',
        },
        method='POST',
    )
    evts = []
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            for evt in events(resp):
                if isinstance(evt, dict):
                    evts.append((evt.get('type', ''), evt))
                else:
                    evts.append((str(evt), {}))
        out['events'] = evts
    except Exception as exc:
        out['events'] = evts
        out['error'] = str(exc)


def wait_active_run(url: str, sid: str, token: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        code, data, _ = req_steering('GET', f'{url}/v1/sessions/{sid}/state', token, sid=sid)
        last = (code, data)
        if code == 200 and isinstance(data, dict):
            if data.get('active_run') is True and data.get('active_response_id'):
                return data
        time.sleep(0.05)
    raise AssertionError(f'active_run never appeared: {last}')


def wait_idle(url: str, sid: str, token: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        code, data, _ = req_steering('GET', f'{url}/v1/sessions/{sid}/state', token, sid=sid)
        last = (code, data)
        if code == 200 and isinstance(data, dict):
            if data.get('active_run') is False:
                return data
        time.sleep(0.05)
    raise AssertionError(f'session never became idle: {last}')


def last_response_id(url: str, sid: str, token: str) -> str:
    code, msgs, _ = req_steering('GET', f'{url}/v1/sessions/{sid}/messages', token, sid=sid)
    assert code == 200, (code, msgs)
    return msgs.get('lastResponseId') or ''


def check_steering_flow(binary: str) -> None:
    seen = []
    gate = threading.Event()
    gate.set()
    entered = threading.Event()
    block_next = {'on': False}

    def handle(body, _idx):
        msgs = body.get('messages') or []
        seen.append(msgs)
        if block_next['on']:
            block_next['on'] = False
            entered.set()
            gate.wait(timeout=15)
        joined = json.dumps(msgs)
        if 'STEER_ALPHA_101' in joined:
            return 'FINAL_AFTER_STEER_ALPHA'
        return f'REPLY_{len(seen)}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        flags = ['--yolo', '--no-projects']

        p1, l1, s1 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            # Turn 1: create session durably
            with send_turn(s1, 'Initial prompt', token=fx.token) as (_, r):
                sid = r.headers['X-Session-ID']
                finish(events(r), 'response.completed')
            prev_rid = last_response_id(s1.url, sid, fx.token)

            # 1) Mid-turn steering: queue, dedupe/replay, conflict, consume, persist
            gate.clear()
            entered.clear()
            block_next['on'] = True
            seen_before = len(seen)
            out = {}
            t = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Turn two prompt', prev_rid, out))
            t.start()
            assert entered.wait(timeout=10), 'provider did not receive turn 2'
            st = wait_active_run(s1.url, sid, fx.token)
            rid = st['active_response_id']
            epoch = st.get('run_epoch') or 1
            assert (st.get('steering') or {}).get('can_steer') is True, st

            # Wrong expected_response_id -> 409 response_owner_conflict
            code, err_body, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'wrong owner', 'delivery': 'steer', 'steering_id': 'st-wrong',
                         'expected_response_id': 'resp_bogus', 'expected_run_epoch': epoch},
                sid=sid,
            )
            assert code == 409 and (err_body.get('error') or {}).get('type') == 'response_owner_conflict', (code, err_body)

            # Queue steering via canonical /steering
            steer_payload = {
                'message': 'STEER_ALPHA_101',
                'delivery': 'steer',
                'steering_id': 'st-alpha',
                'client_message_id': 'st-alpha',
                'expected_response_id': rid,
                'expected_run_epoch': epoch,
            }
            code, res, _ = req_steering('POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token, payload=steer_payload, sid=sid)
            assert code == 200 and res.get('action') == 'steer' and res.get('replayed') is False, (code, res)

            # Dedupe replay with same steering_id and text
            code, res2, _ = req_steering('POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token, payload=steer_payload, sid=sid)
            assert code == 200 and res2.get('replayed') is True, (code, res2)

            # Same steering_id with different text -> 409
            bad_replay = dict(steer_payload, message='DIFFERENT_TEXT')
            code, _, _ = req_steering('POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token, payload=bad_replay, sid=sid)
            assert code == 409, code

            # /state reflects pending_steering
            code, st2, _ = req_steering('GET', f'{s1.url}/v1/sessions/{sid}/state', fx.token, sid=sid)
            assert code == 200, (code, st2)
            pending = st2.get('pending_steering') or []
            assert any(p.get('text') == 'STEER_ALPHA_101' or p.get('id') == 'st-alpha' for p in pending), st2

            # Release turn 2 -> server consumes steering and sends round 2 to provider
            gate.set()
            t.join(timeout=15)
            assert not t.is_alive(), 'turn 2 thread hung'
            assert 'error' not in out, out
            ev_names = [n for n, _ in out['events']]
            assert 'response.completed' in ev_names, ev_names
            assert 'response.steering' in ev_names, ev_names
            assert len(seen) >= seen_before + 2, f'expected follow-up provider call after steering: {seen[seen_before:]}'
            assert 'STEER_ALPHA_101' in json.dumps(seen[-1]), seen[-1]

            st_after = wait_idle(s1.url, sid, fx.token)
            assert not (st_after.get('pending_steering') or []), st_after
            assert not (st_after.get('unsent_steering') or []), st_after

            # 2) Cancel queued steering before consumption
            prev_rid = last_response_id(s1.url, sid, fx.token)
            gate.clear()
            entered.clear()
            block_next['on'] = True
            seen_before = len(seen)
            out3 = {}
            t3 = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Turn three prompt', prev_rid, out3))
            t3.start()
            assert entered.wait(timeout=10), 'provider did not receive turn 3'
            st3 = wait_active_run(s1.url, sid, fx.token)
            rid3 = st3['active_response_id']
            epoch3 = st3.get('run_epoch') or 1

            code, res_c, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'ST_CANCEL_ME_202', 'delivery': 'steer', 'steering_id': 'st-cancel',
                         'client_message_id': 'st-cancel', 'expected_response_id': rid3, 'expected_run_epoch': epoch3},
                sid=sid,
            )
            assert code == 200 and res_c.get('action') == 'steer', (code, res_c)

            qs = urllib.parse.urlencode({'expected_response_id': rid3, 'expected_run_epoch': epoch3})
            code, del_res, _ = req_steering('DELETE', f'{s1.url}/v1/sessions/{sid}/steering/st-cancel?{qs}', fx.token, sid=sid)
            assert code == 200 and del_res.get('cancelled') is True, (code, del_res)

            gate.set()
            t3.join(timeout=15)
            assert not t3.is_alive(), 'turn 3 thread hung'
            assert len(seen) == seen_before + 1, f'cancelled steering triggered extra provider round: {seen[seen_before:]}'
            assert 'ST_CANCEL_ME_202' not in json.dumps(seen[seen_before:]), seen[seen_before:]

            # 3) /stop via /interrupt parks queued steering as unsent_steering and does NOT leak to next turn
            prev_rid = last_response_id(s1.url, sid, fx.token)
            gate.clear()
            entered.clear()
            block_next['on'] = True
            seen_before = len(seen)
            out4 = {}
            t4 = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Turn four prompt', prev_rid, out4))
            t4.start()
            assert entered.wait(timeout=10), 'provider did not receive turn 4'
            st4 = wait_active_run(s1.url, sid, fx.token)
            rid4 = st4['active_response_id']
            epoch4 = st4.get('run_epoch') or 1

            code, _, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'ST_PARKED_ON_STOP_303', 'delivery': 'steer', 'steering_id': 'st-park',
                         'client_message_id': 'st-park', 'expected_response_id': rid4, 'expected_run_epoch': epoch4},
                sid=sid,
            )
            assert code == 200, code

            code, stop_res, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/interrupt', fx.token,
                payload={'message': '/stop', 'expected_response_id': rid4, 'expected_run_epoch': epoch4},
                sid=sid,
            )
            assert code == 200 and stop_res.get('action') == 'cancel', (code, stop_res)

            gate.set()
            t4.join(timeout=15)
            assert not t4.is_alive(), 'turn 4 thread hung'
            st_parked = wait_idle(s1.url, sid, fx.token)
            unsent = st_parked.get('unsent_steering') or []
            assert any(u.get('id') == 'st-park' for u in unsent), st_parked
            assert 'ST_PARKED_ON_STOP_303' not in json.dumps(seen[seen_before:]), seen[seen_before:]

            # Fetch unsent steering payload
            code, unsent_doc, _ = req_steering('GET', f'{s1.url}/v1/sessions/{sid}/steering/unsent/st-park', fx.token, sid=sid)
            assert code == 200 and unsent_doc.get('text') == 'ST_PARKED_ON_STOP_303', (code, unsent_doc)

            # Unrelated turn 5 must NOT receive parked unsent steering
            prev_rid = last_response_id(s1.url, sid, fx.token)
            seen_before = len(seen)
            out5 = {}
            send_stream_async(s1.url, sid, fx.token, 'Unrelated turn five', prev_rid, out5)
            assert 'response.completed' in [n for n, _ in out5['events']], out5
            assert 'ST_PARKED_ON_STOP_303' not in json.dumps(seen[seen_before:]), seen[seen_before:]

            # Discard unsent steering
            code, disc_res, _ = req_steering('DELETE', f'{s1.url}/v1/sessions/{sid}/steering/unsent/st-park', fx.token, sid=sid)
            assert code == 200 and disc_res.get('discarded') is True, (code, disc_res)
            code, st_cleared, _ = req_steering('GET', f'{s1.url}/v1/sessions/{sid}/state', fx.token, sid=sid)
            assert code == 200 and not (st_cleared.get('unsent_steering') or []), st_cleared

            # 4) Queue steering and restart server mid-turn -> survives as unsent_steering
            prev_rid = last_response_id(s1.url, sid, fx.token)
            gate.clear()
            entered.clear()
            block_next['on'] = True
            out6 = {}
            t6 = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Turn six restart', prev_rid, out6))
            t6.start()
            assert entered.wait(timeout=10), 'provider did not receive turn 6'
            st6 = wait_active_run(s1.url, sid, fx.token)
            rid6 = st6['active_response_id']
            epoch6 = st6.get('run_epoch') or 1

            code, _, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'ST_SURVIVES_RESTART_404', 'delivery': 'steer', 'steering_id': 'st-restart',
                         'client_message_id': 'st-restart', 'expected_response_id': rid6, 'expected_run_epoch': epoch6},
                sid=sid,
            )
            assert code == 200, code
        finally:
            stop_proc(p1, l1)
            gate.set()
        t6.join(timeout=10)

        # Restart server on the same DB
        seen.clear()
        p2, l2, s2 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            # Consumed steering from turn 2 persisted in messages and is sent on follow-up
            code, msgs, _ = req_steering('GET', f'{s2.url}/v1/sessions/{sid}/messages', fx.token, sid=sid)
            assert code == 200, (code, msgs)
            assert 'STEER_ALPHA_101' in json.dumps(msgs), msgs

            # Queued steering from interrupted turn 6 survived restart as unsent_steering
            code, st_restarted, _ = req_steering('GET', f'{s2.url}/v1/sessions/{sid}/state', fx.token, sid=sid)
            assert code == 200, (code, st_restarted)
            unsent_r = st_restarted.get('unsent_steering') or []
            assert any(u.get('id') == 'st-restart' for u in unsent_r), st_restarted

            code, unsent_doc2, _ = req_steering('GET', f'{s2.url}/v1/sessions/{sid}/steering/unsent/st-restart', fx.token, sid=sid)
            assert code == 200 and unsent_doc2.get('text') == 'ST_SURVIVES_RESTART_404', (code, unsent_doc2)

            code, disc2, _ = req_steering('DELETE', f'{s2.url}/v1/sessions/{sid}/steering/unsent/st-restart', fx.token, sid=sid)
            assert code == 200 and disc2.get('discarded') is True, (code, disc2)

            # Follow-up turn after restart sees STEER_ALPHA_101 in provider history
            prev_rid = last_response_id(s2.url, sid, fx.token)
            out7 = {}
            send_stream_async(s2.url, sid, fx.token, 'After restart check', prev_rid, out7)
            assert 'response.completed' in [n for n, _ in out7['events']], out7
            assert seen and 'STEER_ALPHA_101' in json.dumps(seen[-1]), seen[-1]
        finally:
            stop_proc(p2, l2)


def check_agent_tool_steering_and_stop(binary: str) -> None:
    """Steering queued during an agent turn with tool calls is injected right
    after the tool results, and POST /v1/sessions/:id/stop cancels + parks."""
    seen = []
    gate = threading.Event()
    gate.set()
    entered = threading.Event()
    mode = {'phase': 'init'}

    def handle(body, _idx):
        msgs = body.get('messages') or []
        seen.append(msgs)
        if mode['phase'] == 'tool_round':
            mode['phase'] = 'after_tool'
            entered.set()
            gate.wait(timeout=15)
            return ('tool', 'call_steer_rf_1', 'read_file', {'path': str(note_path)})
        if mode['phase'] == 'stop_round':
            mode['phase'] = 'idle'
            entered.set()
            gate.wait(timeout=15)
            return 'SHOULD_BE_STOPPED'
        joined = json.dumps(msgs)
        if 'STEER_TOOL_ROUND_505' in joined:
            return 'AGENT_SAW_TOOL_AND_STEER'
        return f'AGENT_OK_{len(seen)}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        note_path = fx.workspace / 'note.txt'
        note_path.write_text('NOTE_CONTENT_777\n', encoding='utf-8')
        write_provider_config(fx, peer)
        # Use default agent so read_file runs in workspace on both Blood and Go.
        flags = ['--default-agent', fx.agent, '--yolo', '--no-projects']
        p1, l1, s1 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            with send_turn(s1, 'Agent turn 1', agent=fx.agent, token=fx.token) as (_, r):
                sid = r.headers['X-Session-ID']
                finish(events(r), 'response.completed')
            prev_rid = last_response_id(s1.url, sid, fx.token)

            # Queue steering during round 1 before tool_calls completes; verify round 2 sees BOTH tool result and steering.
            gate.clear()
            entered.clear()
            mode['phase'] = 'tool_round'
            seen_before = len(seen)
            out = {}
            t = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Read note.txt', prev_rid, out))
            t.start()
            assert entered.wait(timeout=10), 'agent round 1 not reached'
            st = wait_active_run(s1.url, sid, fx.token)
            rid = st['active_response_id']
            epoch = st.get('run_epoch') or 1

            code, res, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'STEER_TOOL_ROUND_505', 'delivery': 'steer', 'steering_id': 'st-tool-1',
                         'client_message_id': 'st-tool-1', 'expected_response_id': rid, 'expected_run_epoch': epoch},
                sid=sid,
            )
            assert code == 200 and res.get('action') == 'steer', (code, res)
            gate.set()
            t.join(timeout=15)
            assert not t.is_alive(), 'agent tool turn hung'
            assert 'response.completed' in [n for n, _ in out['events']], out
            assert len(seen) >= seen_before + 2, seen[seen_before:]
            round2_json = json.dumps(seen[-1])
            assert 'NOTE_CONTENT_777' in round2_json, seen[-1]
            assert 'STEER_TOOL_ROUND_505' in round2_json, seen[-1]

            # POST /v1/sessions/:id/stop cancels active turn and parks queued steering
            prev_rid = last_response_id(s1.url, sid, fx.token)
            gate.clear()
            entered.clear()
            mode['phase'] = 'stop_round'
            out2 = {}
            t2 = threading.Thread(target=send_stream_async, args=(s1.url, sid, fx.token, 'Stoppable turn', prev_rid, out2))
            t2.start()
            assert entered.wait(timeout=10), 'stop round not reached'
            st2 = wait_active_run(s1.url, sid, fx.token)
            rid2 = st2['active_response_id']
            epoch2 = st2.get('run_epoch') or 1

            code, _, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/steering', fx.token,
                payload={'message': 'ST_PARK_BY_STOP_606', 'delivery': 'steer', 'steering_id': 'st-stop-park',
                         'client_message_id': 'st-stop-park', 'expected_response_id': rid2, 'expected_run_epoch': epoch2},
                sid=sid,
            )
            assert code == 200, code

            code, stop_body, _ = req_steering(
                'POST', f'{s1.url}/v1/sessions/{sid}/stop', fx.token,
                payload={'expected_response_id': rid2, 'expected_run_epoch': epoch2},
                sid=sid,
            )
            assert code == 200 and stop_body.get('status') in ('cancelling', 'cancelled'), (code, stop_body)
            gate.set()
            t2.join(timeout=15)
            assert not t2.is_alive(), 'stopped turn hung'
            st_after = wait_idle(s1.url, sid, fx.token)
            assert any(u.get('id') == 'st-stop-park' for u in (st_after.get('unsent_steering') or [])), st_after

            # Idle POST /stop with empty JSON object returns 200
            code, idle_stop, _ = req_steering('POST', f'{s1.url}/v1/sessions/{sid}/stop', fx.token, payload={}, sid=sid)
            assert code == 200 and idle_stop.get('status') == 'cancelling', (code, idle_stop)
        finally:
            stop_proc(p1, l1)
            gate.set()


def _body_shape(messages):
    out = []
    for m in messages:
        parts = []
        for q in (m.get('parts') or m.get('content') or []):
            if isinstance(q, dict):
                parts.append((q.get('type'), str(q.get('text') or q.get('tool_name') or q.get('name') or '')[:50]))
        out.append((m.get('role'), parts))
    return out


def _history_shape(messages):
    out = []
    for x in messages:
        if x.get('role') == 'system':
            continue
        if x.get('tool_calls'):
            out.append(('assistant', 'CALL'))
        elif x.get('role') == 'tool':
            # Continuity privacy filter on Blood omits historical tool text; verify role & non-empty content.
            out.append(('tool', '<TOOL>' if (x.get('content') or '') else ''))
        else:
            c = x.get('content')
            out.append((x.get('role'), c if isinstance(c, str) else json.dumps(c)))
    return out


def check_steering_order_and_recovery(binary: str) -> None:
    """Verify exact message order, next-turn history, and unsent_steering across
    all steercmp.py scenarios on both Go and Blood: plain, two steers, tools,
    agent text end, stop/kill after consumed (tool and plain)."""
    scenarios = [
        (
            'plain', False, ['R1', 'FIRST', 'SECOND', 'R3'], None, ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('text', 'FIRST')]), ('user', [('text', 'STEER_A')]), ('assistant', [('text', 'SECOND')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'FIRST'),
             ('user', 'STEER_A'), ('assistant', 'SECOND'), ('user', 'T3')],
        ),
        (
            'two steers', False, ['R1', 'FIRST', 'SECOND', 'R3'], None, ('SA', 'SB'),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('text', 'FIRST')]), ('user', [('text', 'SA')]), ('user', [('text', 'SB')]),
             ('assistant', [('text', 'SECOND')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'FIRST'),
             ('user', 'SA'), ('user', 'SB'), ('assistant', 'SECOND'), ('user', 'T3')],
        ),
        (
            'tools', True, ['R1', 'TOOL', 'TOOL', 'DONE', 'R3'], None, ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('tool_call', 'read_file')]), ('tool', []), ('user', [('text', 'STEER_A')]),
             ('assistant', [('tool_call', 'read_file')]), ('tool', []), ('assistant', [('text', 'DONE')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'CALL'), ('tool', '<TOOL>'),
             ('user', 'STEER_A'), ('assistant', 'CALL'), ('tool', '<TOOL>'), ('assistant', 'DONE'), ('user', 'T3')],
        ),
        (
            'agent text end', True, ['R1', 'FIRST', 'TOOL', 'DONE', 'R3'], None, ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('text', 'FIRST')]), ('user', [('text', 'STEER_A')]),
             ('assistant', [('tool_call', 'read_file')]), ('tool', []), ('assistant', [('text', 'DONE')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'FIRST'), ('user', 'STEER_A'),
             ('assistant', 'CALL'), ('tool', '<TOOL>'), ('assistant', 'DONE'), ('user', 'T3')],
        ),
        (
            'stop after consumed', True, ['R1', 'TOOL', 'X', 'R3'], 'stop', ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('tool_call', 'read_file')]), ('tool', []), ('user', [('text', 'STEER_A')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'CALL'), ('tool', '<TOOL>'),
             ('user', 'STEER_A'), ('user', 'T3')],
        ),
        (
            'stop after consumed plain', False, ['R1', 'FIRST', 'X', 'R3'], 'stop', ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('text', 'FIRST')]), ('user', [('text', 'STEER_A')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'FIRST'),
             ('user', 'STEER_A'), ('user', 'T3')],
        ),
        (
            'kill after consumed', True, ['R1', 'TOOL', 'X', 'R3'], 'kill', ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('tool_call', 'read_file')]), ('tool', []), ('user', [('text', 'STEER_A')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'CALL'), ('tool', '<TOOL>'),
             ('user', 'STEER_A'), ('user', 'T3')],
        ),
        (
            'kill plain', False, ['R1', 'FIRST', 'X', 'R3'], 'kill', ('STEER_A',),
            [('user', [('text', 'T1')]), ('assistant', [('text', 'R1')]), ('user', [('text', 'T2')]),
             ('assistant', [('text', 'FIRST')]), ('user', [('text', 'STEER_A')])],
            [('user', 'T1'), ('assistant', 'R1'), ('user', 'T2'), ('assistant', 'FIRST'),
             ('user', 'STEER_A'), ('user', 'T3')],
        ),
    ]

    for name, agent, script, act, steers, want_bodies, want_hist in scenarios:
        gate = threading.Event()
        entered = threading.Event()
        gate2 = threading.Event()
        entered2 = threading.Event()
        seen = []
        n = {'i': 0}

        def handle(body, _idx, script=script, act=act, gate=gate, entered=entered, gate2=gate2, entered2=entered2, seen=seen, n=n):
            i = n['i']
            n['i'] += 1
            seen.append(body.get('messages') or [])
            if i == 1:
                entered.set()
                gate.wait(timeout=15)
            if i == 2 and act:
                entered2.set()
                gate2.wait(timeout=15)
            r = script[i] if i < len(script) else f'LATE{i}'
            return ('tool', f'c{i}', 'read_file', {'path': str(note)}) if r == 'TOOL' else r

        with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
            note = fx.workspace / 'n.txt'
            note.write_text('NOTE\n', encoding='utf-8')
            write_provider_config(fx, peer)
            fl = (['--default-agent', fx.agent] if agent else []) + ['--yolo', '--no-projects']
            p, l, s = launch_unpinned(fx, binary, fl, auth=True)
            tok = fx.token
            try:
                with send_turn(s, 'T1', agent=fx.agent if agent else '', token=tok) as (_, r):
                    sid = r.headers['X-Session-ID']
                    finish(events(r), 'response.completed')
                out = {}
                t = threading.Thread(target=send_stream_async, args=(s.url, sid, tok, 'T2', last_response_id(s.url, sid, tok), out))
                t.start()
                assert entered.wait(timeout=10), name
                st = wait_active_run(s.url, sid, tok)
                rid = st['active_response_id']
                ep = st.get('run_epoch') or 1
                for k, x in enumerate(steers):
                    c, b, _ = req_steering(
                        'POST', f'{s.url}/v1/sessions/{sid}/steering', tok, sid=sid,
                        payload={'message': x, 'delivery': 'steer', 'steering_id': f's{k}',
                                 'client_message_id': f's{k}', 'expected_response_id': rid, 'expected_run_epoch': ep},
                    )
                    assert c == 200, (name, c, b)
                gate.set()
                if act:
                    assert entered2.wait(timeout=10), name
                    if act == 'stop':
                        req_steering('POST', f'{s.url}/v1/responses/{rid}/cancel', tok, sid=sid, payload={})
                    elif act == 'kill':
                        p.kill()
                        p.wait(timeout=5)
                        l.close()
                    time.sleep(0.2)
                    gate2.set()
                t.join(timeout=15)
                if act == 'kill':
                    db_path = fx.root / 'sessions.db'
                    with sqlite3.connect(db_path) as db:
                        db.execute("UPDATE serve_response_lifecycle SET lease_expires_at = '2000-01-01T00:00:00Z' WHERE state = 'running'")
                    p, l, s = launch_unpinned(fx, binary, fl, auth=True)
                st_after = wait_idle(s.url, sid, tok)
                assert (st_after.get('unsent_steering') or []) == [], (name, st_after)
                c, m, _ = req_steering('GET', f'{s.url}/v1/sessions/{sid}/messages', tok, sid=sid)
                assert c == 200, (name, c, m)
                got_bodies = _body_shape(m.get('messages') or [])
                assert got_bodies == want_bodies, (name, got_bodies, want_bodies)

                # Verify steering left session_pending_steering cleanly.
                db_path = fx.root / 'sessions.db'
                with sqlite3.connect(db_path) as db:
                    leftover = db.execute(
                        'SELECT id, owner_kind FROM session_pending_steering WHERE session_id = ?',
                        (sid,),
                    ).fetchall()
                assert leftover == [], (name, leftover)

                # Verify follow-up turn sees the exact incremental transcript.
                seen.clear()
                o3 = {}
                prev3 = last_response_id(s.url, sid, tok)
                send_stream_async(s.url, sid, tok, 'T3', prev3, o3)
                assert 'response.completed' in [ev for ev, _ in o3.get('events') or []], (name, o3)
                assert seen, (name, 'T3 did not reach provider')
                got_hist = _history_shape(seen[0])
                assert got_hist == want_hist, (name, got_hist, want_hist)
            finally:
                gate.set()
                gate2.set()
                stop_proc(p, l)


def check_atomic_claim_failure_does_not_drop_pending(binary: str) -> None:
    """When saving a claimed steering message fails in SQLite, the error is not
    ignored and the pending row must remain in session_pending_steering."""
    gate = threading.Event()
    entered = threading.Event()
    n = {'i': 0}

    def handle(_body, _idx):
        i = n['i']
        n['i'] += 1
        if i == 1:
            entered.set()
            gate.wait(timeout=15)
            return 'FIRST'
        return f'R{i}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        fl = ['--yolo', '--no-projects']
        p, l, s = launch_unpinned(fx, binary, fl, auth=True)
        tok = fx.token
        try:
            with send_turn(s, 'T1', agent='', token=tok) as (_, r):
                sid = r.headers['X-Session-ID']
                finish(events(r), 'response.completed')
            out = {}
            t = threading.Thread(target=send_stream_async, args=(s.url, sid, tok, 'T2', last_response_id(s.url, sid, tok), out))
            t.start()
            assert entered.wait(timeout=10)
            st = wait_active_run(s.url, sid, tok)
            rid = st['active_response_id']
            ep = st.get('run_epoch') or 1
            c, b, _ = req_steering(
                'POST', f'{s.url}/v1/sessions/{sid}/steering', tok, sid=sid,
                payload={'message': 'MUST_NOT_VANISH', 'delivery': 'steer', 'steering_id': 's-atomic',
                         'client_message_id': 's-atomic', 'expected_response_id': rid, 'expected_run_epoch': ep},
            )
            assert c == 200, (c, b)

            # Inject a trigger that aborts inserting the claimed steering user row.
            db_path = fx.root / 'sessions.db'
            with sqlite3.connect(db_path) as db:
                db.execute(
                    "CREATE TRIGGER fail_steering_insert BEFORE INSERT ON messages "
                    "WHEN NEW.client_message_id = 's-atomic' "
                    "BEGIN SELECT RAISE(ABORT, 'injected steering save failure'); END"
                )
            gate.set()
            t.join(timeout=15)
            # On Blood (atomic DELETE+INSERT in one transaction), the transaction rolls back
            # so the row stays in session_pending_steering and gets parked as unsent.
            # On Go (AddMessage before DeletePendingSteering), the error may surface or leave
            # the row pending; either way, MUST_NOT_VANISH must never silently disappear from both!
            with sqlite3.connect(db_path) as db:
                in_messages = db.execute(
                    "SELECT COUNT(*) FROM messages WHERE session_id = ? AND client_message_id = 's-atomic'",
                    (sid,),
                ).fetchone()[0]
                in_pending = db.execute(
                    "SELECT COUNT(*) FROM session_pending_steering WHERE session_id = ? AND id = 's-atomic'",
                    (sid,),
                ).fetchone()[0]
            assert in_messages == 0 and in_pending == 1, (in_messages, in_pending, out)
        finally:
            gate.set()
            stop_proc(p, l)


def check_second_server_leaves_live_steering_alone(binary):
    """Starting another server on the same database must not take over guidance
    that a running turn on the first server still has queued."""
    gate = threading.Event()
    entered = threading.Event()
    step = {'i': 0}

    def handle(_body, _path):
        i = step['i']
        step['i'] += 1
        if i == 0:
            entered.set()
            gate.wait(20)
        return ['FIRST', 'SECOND'][min(i, 1)]

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        flags = ['--yolo', '--no-projects']
        servers = [launch_unpinned(fx, binary, flags, auth=True)]
        url = servers[0][2].url
        try:
            out = {}
            turn = threading.Thread(target=send_stream_async, args=(url, '', fx.token, 'T1', '', out))
            turn.start()
            assert entered.wait(10), 'provider did not receive the turn'
            db_path = next(fx.root.rglob('sessions.db'))
            with sqlite3.connect(db_path) as db:
                sid = db.execute('SELECT id FROM sessions').fetchone()[0]
            state = wait_active_run(url, sid, fx.token)
            code, body, _ = req_steering(
                'POST', f'{url}/v1/sessions/{sid}/steering', fx.token, sid=sid,
                payload={'message': 'QUEUED', 'delivery': 'steer', 'steering_id': 's-live', 'client_message_id': 's-live',
                         'expected_response_id': state['active_response_id'],
                         'expected_run_epoch': state.get('run_epoch') or 1},
            )
            assert code == 200, (code, body)
            servers.append(launch_unpinned(fx, binary, flags, auth=True))
            code, state, _ = req_steering('GET', f'{url}/v1/sessions/{sid}/state', fx.token, sid=sid)
            assert code == 200 and not state.get('unsent_steering'), state
            assert [item['id'] for item in state.get('pending_steering') or []] == ['s-live'], state
            gate.set()
            turn.join(15)
            _, doc, _ = req_steering('GET', f'{url}/v1/sessions/{sid}/messages', fx.token, sid=sid)
            texts = [part.get('text') for message in doc['messages'] for part in message['parts']]
            assert texts == ['T1', 'FIRST', 'QUEUED', 'SECOND'], texts
        finally:
            gate.set()
            for proc, log, _ in servers:
                stop_proc(proc, log)


def main() -> None:
    binary = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else './term-llm')
    check_steering_flow(binary)
    check_agent_tool_steering_and_stop(binary)
    check_steering_order_and_recovery(binary)
    check_atomic_claim_failure_does_not_drop_pending(binary)
    check_second_server_leaves_live_steering_alone(binary)
    print(f'ok: web steering verified on {binary}')


if __name__ == '__main__':
    main()
