"""Reusable CLI definition, live progress, automatic once, and cron run-now."""
from datetime import datetime, timedelta, timezone
import json
import secrets
import sys
import time

from named_agent_job_fixture import Fixture, READ_FILE, READ_ID


def progress(fx, rid):
    events = fx.run_events(rid)
    assert all(e['run_id'] == rid for e in events)
    ids = [e['id'] for e in events]
    assert ids == sorted(set(ids))
    start, end = [e for e in events if e['event_type'].startswith('tool_')]
    assert start['event_type'] == 'tool_start' and end['event_type'] == 'tool_end'
    assert start['data']['tool'] == end['data']['tool'] == 'read_file'
    assert start['data']['id'] == end['data']['id'] == 'call-1' and end['data']['success']
    assert not any(v in json.dumps(events) for v in (fx.read_value, fx.deny_value, READ_FILE, READ_ID, fx.token))
    return events


def finish(fx, job, rid):
    run = fx.wait(rid)
    assert run['job_id'] == job['id'] and run['id'] == rid
    assert run['status'] == 'succeeded' and run['exit_reason'] == 'natural_completion', run
    assert run['response'] == fx.read_answer and not run.get('session_id')
    assert (run['turn_count'], run['input_tokens'], run['output_tokens']) == (2, 36, 14)
    events = progress(fx, rid)
    assert [e['event_type'] for e in events] == [
        'queued', 'running', 'phase', 'turn_complete', 'tool_start', 'tool_end',
        'phase', 'turn_complete', 'succeeded']
    assert events[-1]['data']['status'] == run['status']
    assert fx.cli_json('active', '--json') == []
    return run


def rotate(fx):
    # A subsequent dispatch must read again, not reuse its predecessor's answer.
    fx.read_value = 'observation-' + secrets.token_hex(16)
    fx.read_answer = f'Observed repository value: {fx.read_value}.'
    fx.read_path.write_text(fx.read_value + '\n', encoding='utf-8')


def journey(binary):
    with Fixture(binary, hold='after_read') as fx:
        (fx.server_cwd / READ_FILE).write_text(fx.deny_value + '\n', encoding='utf-8')
        spec = fx.job('reusable')
        definition = fx.server_cwd / 'job.json'
        definition.write_text(json.dumps(spec), encoding='utf-8')
        job = fx.cli_json('create', '--file', definition, '--json')
        assert fx.cli_json('get', job['name'], '--json')['runner_config'] == spec['runner_config']
        assert not fx.requests
        queued = fx.trigger(job['name'])
        assert queued['status'] == 'queued' and queued['trigger'] == 'manual'
        rid = queued['id']
        fx.wait_held()
        active, = fx.cli_json('active', '--json')
        assert active['run_id'] == rid and active['status'] == 'running'
        pending = fx.run_get(rid)
        assert pending['status'] == 'running' and not pending.get('response')
        assert progress(fx, rid)[-1]['event_type'] == 'phase'
        fx.release()
        first = finish(fx, job, rid)
        rotate(fx)
        second = finish(fx, job, fx.trigger(job['id'])['id'])
        assert second['id'] != rid and second['response'] != first['response']
        assert fx.run_get(rid) == first

        rotate(fx)
        fx.arm('after_read')
        due = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=3)
        stamp = due.strftime('%Y-%m-%dT%H:%M:%SZ')
        once = fx.create(fx.job('scheduled', trigger_type='once', trigger_config={'run_at': stamp}))
        assert once['enabled'] and once['next_run_at'] == stamp
        # No client request while waiting: only the scheduler can cause this read.
        fx.wait_held(timeout=9)
        assert datetime.now(timezone.utc) >= due
        automatic, = fx.cli_json('runs', 'scheduled', '--json')
        assert automatic['trigger'] == 'schedule' and automatic['scheduled_for'] == stamp
        fx.release()
        finish(fx, once, automatic['id'])
        saved = fx.cli_json('get', once['id'], '--json')
        assert not saved['enabled'] and not saved.get('next_run_at')
        assert fx.cli('trigger', 'scheduled').returncode != 0

        rotate(fx)
        month = (due.month + 1) % 12 + 1
        cron = fx.create(fx.job('recurring', trigger_type='cron',
                                trigger_config={'expression': f'30 8 12 {month} *', 'timezone': 'UTC'}))
        next_run = cron['next_run_at']
        assert datetime.fromisoformat(next_run.replace('Z', '+00:00')) > due + timedelta(days=20)
        now = fx.trigger('recurring')
        assert now['trigger'] == 'manual'
        finish(fx, cron, now['id'])
        assert fx.cli_json('get', 'recurring', '--json')['next_run_at'] == next_run
        time.sleep(1.1)  # leave the scheduler idle over another due tick
        assert [r['id'] for r in fx.cli_json('runs', 'scheduled', '--json')] == [automatic['id']]
        assert len(fx.requests) == 8
    print('OK: reusable x2, autonomous once disabled, manual cron schedule preserved; 4 reads, 8 POSTs')


if __name__ == '__main__':
    journey(sys.argv[1])
