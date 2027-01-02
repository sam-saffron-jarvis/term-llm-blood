#!/usr/bin/env python3
"""A running shell command in serve web must not block state, reload, or cancel.

Covers commands allowed by browser approval, Guardian review, the profile allow
list, and --yolo: while `sleep 3; touch marker` runs, GET /v1/sessions/{sid}/state
and a page reload answer promptly, and POST /v1/responses/{rid}/cancel kills the
subprocess group so `marker` is never created.
"""

from pathlib import Path
import sys
import time

from web_agent_fixture import Fixture, receipt, tool_call
from test_web_agent_controls import events, finish, json_request, request, start, text_of, until_prompt
from test_web_agent_approval_modes import ALLOW_VERDICT, GuardianPeer, serve_with_flags, stop_proc


def wait_for_tool_start(stream, expected_name='shell', deadline_s=5.0):
    end = time.monotonic() + deadline_s
    rid = ''
    for ev in stream:
        if ev.get('type') == 'response.created':
            rid = ev['response']['id']
        if ev.get('type') == 'response.tool_exec.start' and ev.get('tool_name') == expected_name:
            return rid, ev
        assert time.monotonic() < end, ('timed out waiting for tool_exec.start', ev)
    raise AssertionError('stream ended before response.tool_exec.start')


def verify_concurrent_state_reload_and_cancel(server, sid, rid, marker, phase):
    # State must answer promptly while the shell command is running.
    t0 = time.monotonic()
    state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=server.token)
    dt_state = time.monotonic() - t0
    assert state.get('active_response_id') == rid, (phase, state)
    assert dt_state < 0.8, (phase, 'state blocked behind shell command', dt_state)

    # Page reload HTML + selected-session bootstrap must also answer promptly.
    t1 = time.monotonic()
    with request(server, 'GET', '/', token=server.token) as (_, resp):
        assert resp.status == 200, (phase, resp.status)
        html = resp.read().decode('utf-8')
    dt_html = time.monotonic() - t1
    assert 'TERM_LLM' in html, (phase, html[:200])
    assert dt_html < 0.8, (phase, 'page reload blocked behind shell command', dt_html)

    t2 = time.monotonic()
    boot = json_request(
        server, 'GET',
        f'/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}',
        sid=sid, token=server.token,
    )
    dt_boot = time.monotonic() - t2
    assert boot.get('selected_session', {}).get('id') == sid, (phase, boot)
    assert dt_boot < 0.8, (phase, 'reload bootstrap blocked behind shell command', dt_boot)

    # Cancel must answer promptly and terminate the shell process group before `touch`.
    t3 = time.monotonic()
    json_request(server, 'POST', f'/v1/responses/{rid}/cancel', payload={}, sid=sid, token=server.token)
    dt_cancel = time.monotonic() - t3
    assert dt_cancel < 0.8, (phase, 'cancel blocked behind shell command', dt_cancel)

    # Response must reach cancelled quickly (not wait for sleep to end).
    t4 = time.monotonic()
    status = None
    while time.monotonic() - t4 < 1.5:
        snap = json_request(server, 'GET', f'/v1/responses/{rid}', sid=sid, token=server.token)
        status = snap.get('status')
        if status in ('cancelled', 'failed', 'completed'):
            break
        time.sleep(0.03)
    dt_term = time.monotonic() - t4
    assert status == 'cancelled', (phase, status, dt_term)
    assert dt_term < 0.8, (phase, 'response did not terminate promptly after cancel', dt_term)

    # Wait past the full 1.5s sleep duration to prove the process group was killed
    # and the trailing `touch` never executed.
    time.sleep(1.7)
    assert not marker.exists(), (phase, 'cancelled shell command still created marker')


def check_prompt_approval(binary):
    marker_name = 'prompt_marker'

    def peer(body, index):
        if index == 0:
            return tool_call('sh-prompt', 'shell', {'command': f'sleep 1.5; touch {marker_name}'})
        raise AssertionError('unexpected second provider round after cancel')

    with Fixture(peer, enabled=('read_file', 'shell')) as fx:
        proc, log_file, server = serve_with_flags(fx, binary, ['--approval', 'prompt'])
        try:
            with start(server, 'Run slow command.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid = resp.headers['X-Response-ID']
                stream = events(resp)
                prompt = until_prompt(stream)
                aid = prompt['approval_id']
                choices = {item['choice']: item['index'] for item in prompt['options']}
                json_request(
                    server, 'POST', f'/v1/sessions/{sid}/approval',
                    payload={'approval_id': aid, 'response_id': rid, 'choice': choices['once'], 'resume_auto': False},
                    sid=sid, token=fx.token,
                )
                time.sleep(0.15)
                verify_concurrent_state_reload_and_cancel(
                    server, sid, rid, fx.workspace / marker_name, 'prompt',
                )
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def check_guardian_approval(binary):
    marker_name = 'guardian_marker'

    def peer(body, index):
        if index == 0:
            return tool_call('sh-guard', 'shell', {'command': f'sleep 1.5; touch {marker_name}'})
        raise AssertionError('unexpected second provider round after cancel')

    with GuardianPeer([ALLOW_VERDICT]) as guard:
        extra = (
            'guardian:\n'
            '  provider: judge\n'
            '  model: judge-model\n'
            '  timeout_seconds: 5\n'
        )
        with Fixture(peer, enabled=('read_file', 'shell'), config_extra=extra) as fx:
            cfg_text = fx.config.read_text(encoding='utf-8').replace(
                'providers:\n',
                (
                    'providers:\n'
                    '  judge:\n'
                    '    type: openai_compatible\n'
                    '    model: judge-model\n'
                    f'    base_url: {guard.url}/v1\n'
                    '    api_key: judge-fixture\n'
                ),
                1,
            )
            fx.config.write_text(cfg_text, encoding='utf-8')
            proc, log_file, server = serve_with_flags(fx, binary, ['--auto'])
            try:
                with start(server, 'Run slow command via guardian.', agent=fx.agent, token=fx.token) as (_, resp):
                    sid = resp.headers['X-Session-ID']
                    rid, _ = wait_for_tool_start(events(resp))
                    deadline = time.monotonic() + 3.0
                    while not guard.requests and time.monotonic() < deadline:
                        time.sleep(0.02)
                    assert guard.requests, 'guardian reviewer was never called'
                    time.sleep(0.2)
                    verify_concurrent_state_reload_and_cancel(
                        server, sid, rid, fx.workspace / marker_name, 'guardian',
                    )
            finally:
                stop_proc(proc, log_file)
            fx.assert_clean()


def check_allowlist_approval(binary):
    marker_name = 'allowlist_marker'

    def peer(body, index):
        if index == 0:
            return tool_call('sh-allow', 'shell', {'command': f'sleep 1.5; touch {marker_name}'})
        raise AssertionError('unexpected second provider round after cancel')

    with Fixture(peer, enabled=('read_file', 'shell')) as fx:
        manifest = fx.bundle / 'agent.yaml'
        manifest.write_text(
            manifest.read_text(encoding='utf-8')
            + 'shell:\n  allow:\n    - "sleep *"\n    - "touch *"\n',
            encoding='utf-8',
        )
        proc, log_file, server = serve_with_flags(fx, binary, ['--approval', 'prompt'])
        try:
            with start(server, 'Run allowlisted slow command.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid, _ = wait_for_tool_start(events(resp))
                time.sleep(0.15)
                verify_concurrent_state_reload_and_cancel(
                    server, sid, rid, fx.workspace / marker_name, 'allowlist',
                )
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def check_yolo_approval(binary):
    marker_name = 'yolo_marker'
    phase = {'run': 0}

    def peer(body, index):
        if phase['run'] == 0:
            return tool_call('sh-yolo-cancel', 'shell', {'command': f'sleep 1.5; touch {marker_name}'})
        if phase['run'] == 1:
            phase['run'] = 2
            return tool_call('sh-yolo-ok', 'shell', {'command': 'printf "hello-async"'})
        out = receipt(body['messages'], 'sh-yolo-ok', 'shell', {'command': 'printf "hello-async"'})
        assert 'hello-async' in out, out
        return 'async-ok'

    with Fixture(peer, enabled=('read_file', 'shell')) as fx:
        proc, log_file, server = serve_with_flags(fx, binary, ['--yolo'])
        try:
            with start(server, 'Run slow command under yolo.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid, _ = wait_for_tool_start(events(resp))
                time.sleep(0.15)
                verify_concurrent_state_reload_and_cancel(
                    server, sid, rid, fx.workspace / marker_name, 'yolo',
                )

            # Follow-up normal shell command still completes cleanly after cancellation.
            phase['run'] = 1
            with start(server, 'Run quick echo.', agent=fx.agent, token=fx.token) as (_, resp):
                done = finish(events(resp), 'response.completed')
            assert text_of(done) == 'async-ok', done
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def main():
    binary = Path(sys.argv[1]).resolve()
    check_prompt_approval(binary)
    check_guardian_approval(binary)
    check_allowlist_approval(binary)
    check_yolo_approval(binary)
    print('web non-blocking shell ok')


if __name__ == '__main__':
    main()
