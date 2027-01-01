#!/usr/bin/env python3
"""Installed opt-ins and independent foreground/background lifetimes, via the live Web API."""

import json
from pathlib import Path
import signal
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import tool_call, tool_names
from queue_agent_fixture import (CHILD_AGENT, CHILD_MODEL, PARENT_MODEL, QUEUE_ID,
                         QUEUE_PROMPT, WAIT_PROMPT, WORKER_TIMEOUT, Fixture)
from test_web_agent_controls import PROMPT, finish, json_request
from test_web_delegation_policy import replace
from test_queue_agent_controls import (OPEN, Controls, assert_admissions, assert_counts, no_notice,
                               plain_turn, queue, turn, wait_notice)


def incomplete_opt_in(binary, removed):
    def forced(body, index):
        assert index == 0 and tool_names(body) == {'read_file'}
        return tool_call(QUEUE_ID, 'queue_agent', fx.queue_args)

    with Fixture(reply=forced) as fx:
        replace(fx.bundle / 'agent.yaml', f', "{removed}"', '')
        with fx.serve(binary) as server, watch_effect(fx.child_path, opens=True) as opened:
            with turn(server, fx, QUEUE_PROMPT) as (_, _, stream):
                rows = finish(stream, 'response.failed')
            assert all(row['type'] != PROMPT for row in rows)
            assert_counts(fx, 1, 0)
            assert not opened() and not list(fx.home.rglob('web-jobs-*.sqlite3'))


def blocked_worker(binary, file, original, replacement):
    with Controls() as fx:
        paths = {'config': fx.config, 'worker': fx.child_bundle / 'agent.yaml',
                 'parent': fx.bundle / 'agent.yaml'}
        replace(paths[file], original, replacement)
        with fx.serve(binary) as server, watch_effect(fx.child_path, opens=True) as opened:
            sid, refusal = fx.probe(server, 'queue_agent', fx.queue_args)
            assert 'unavailable' in refusal and 'run_id' not in refusal
            no_notice(server, sid)
            assert not opened()
            assert_counts(fx, 2, 0)
            assert_admissions(fx, 0)


def cancel_wait(binary):
    with Fixture() as fx, fx.serve(binary) as server, watch_effect(fx.child_path, opens=True) as opened:
        sid, _ = queue(server, fx, opened)
        fx.wait_held()
        with turn(server, fx, WAIT_PROMPT, sid=sid) as (_, rid, stream):
            for row in stream:
                if row['type'] == 'response.tool_exec.start':
                    assert row['tool_name'] == 'wait_for_jobs'
                    break
            else:
                raise AssertionError('wait never started')
            ack = json_request(server, 'POST', f'/v1/responses/{rid}/cancel',
                               sid=sid, token=server.token, payload={})
            assert ack['status'] == 'cancelling'
            finish(stream, 'response.cancelled')
        fx.wait_held()
        assert not opened()
        assert_counts(fx, 3, 1)
        no_notice(server, sid)
        fx.release_child()
        wait_notice(server, sid, fx, 'succeeded')
        _, answer, _ = plain_turn(server, fx, WAIT_PROMPT, sid=sid)
        assert answer == fx.wait_answer and fx.wait_receipt['response'] == fx.child_answer
        assert_counts(fx, 5, 2)
        assert_admissions(fx, 1)
        assert opened() == [OPEN]


def worker_timeout(binary):
    with Controls() as fx:
        replace(fx.bundle / 'agent.yaml', f'timeout: {WORKER_TIMEOUT}', 'timeout: 2')
        with fx.serve(binary) as server, watch_effect(fx.child_path, opens=True) as opened:
            sid, _ = queue(server, fx, opened)
            fx.wait_held()
            fx.wait_disconnected()
            wait_notice(server, sid, fx, 'timed_out')
            _, raw = fx.probe(server, 'wait_for_jobs', {'job_ids': [fx.job_id]}, sid=sid, success=True)
            [result] = json.loads(raw)
            assert result['run_id'] == fx.run_id and result['status'] == 'timed_out'
            assert result['exit_reason'] == 'timeout' and not result.get('response')
            assert not opened()
            assert_counts(fx, 4, 1)
            assert_admissions(fx, 1)


def main(binary):
    assert Path(binary).is_absolute()
    for tool in ('queue_agent', 'wait_for_jobs'):
        incomplete_opt_in(binary, tool)
    blocked_worker(binary, 'parent', f'allowed_agents: [{CHILD_AGENT}]', 'allowed_agents: [other]')
    blocked_worker(binary, 'parent', f', "ollama:{CHILD_MODEL}"', '')
    blocked_worker(binary, 'worker', f'["ollama:{CHILD_MODEL}"]', f'["ollama:{PARENT_MODEL}"]')
    blocked_worker(binary, 'config', f'[{PARENT_MODEL}, {CHILD_MODEL}]', f'[{PARENT_MODEL}]')
    blocked_worker(binary, 'config', '      max_turns: 3', '      max_turns: 3\n      tools_disabled: [read_file]')
    blocked_worker(binary, 'worker', 'workspace: none\n', '')
    cancel_wait(binary)
    worker_timeout(binary)


if __name__ == '__main__':
    signal.alarm(75)
    main(sys.argv[1])
    signal.alarm(0)
    print('OK: exact installed opt-ins, model/reader ceilings, foreground wait cancellation, worker timeout')
