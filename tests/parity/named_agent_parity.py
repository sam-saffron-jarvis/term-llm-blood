#!/usr/bin/env python3
"""Compare the same installed-agent jobs journey on Go, the previous build and this one.

Usage: python3 -B tests/parity/named_agent_parity.py ABS_BINARY go|previous|current

The loopback oracle answers only after seeing the installed-only system marker
and an exactly paired read of a withheld value. The previous build must reject this canonical
job before inference, not silently fall back to an unnamed text job. Go offers
additional tools on the wire; the oracle never invokes any of them.
"""

import argparse
import json
import os
from pathlib import Path
import time

from web_agent_fixture import READ_FILE, READ_ID, tool_names
from named_agent_job_fixture import FINAL_USAGE, READ_USAGE, Fixture


GO_TOOLS = {'read_file', 'read_url', 'web_search'}
JOB_NAME = 'parity-workspace-read'


class ParityFixture(Fixture):
    def _setup(self, root):
        super()._setup(root)
        # A wrong cwd cannot accidentally produce acceptable evidence: the
        # listening process starts next to this same-name, wrong-value file.
        (self.server_cwd / READ_FILE).write_text(self.deny_value + '\n', encoding='utf-8')

    def reply(self, body, index):
        assert index < 2, 'unexpected extra inference request'
        expected = GO_TOOLS if self._go else {'read_file'}
        assert tool_names(body) == expected, ('unexpected advertised tools', tool_names(body))
        return super().reply(body, index)


def wait_events(fx, run_id, event_type):
    deadline = time.monotonic() + 3
    while True:
        events = fx.run_events(run_id)
        if any(e['event_type'] == event_type for e in events):
            return events
        assert time.monotonic() < deadline, f'{event_type} event was not recorded'
        time.sleep(0.05)


def progress(events, run_id, event_call_id):
    matches = [e for e in events if e['event_type'] in ('tool_start', 'tool_end')]
    assert [e['event_type'] for e in matches] == ['tool_start', 'tool_end'], matches
    for event in matches:
        assert event['run_id'] == run_id
        assert event['data']['id'] == event_call_id and event['data']['tool'] == 'read_file', event
    assert matches[1]['data']['success'] is True, matches[1]


def usage(value):
    assert value['turn_count'] == 2
    for index, key in enumerate(('input_tokens', 'output_tokens')):
        assert value[key] == READ_USAGE[index] + FINAL_USAGE[index], (key, value[key])


def prior_rejection(created, fx, definition):
    assert created.returncode != 0 and '400' in created.stderr, (created.stdout, created.stderr)
    # The previous build's CLI discards the HTTP detail. Verify the exact native runner-config
    # rejection rather than accepting an auth, parsing, or startup failure.
    status, detail = fx.api('POST', '/v2/jobs', definition)
    assert status == 400 and 'unsupported llm runner_config field' in json.dumps(detail), detail
    assert not fx.cli_json('list', '--json'), 'rejected definition created a job'
    assert not fx.cli_json('runs', '--json') and not fx.requests, 'rejected definition created a run'


def drive(binary, mode):
    with ParityFixture(binary, hold='after_read', go=(mode == 'go'), extra=('--no-search',)) as fx:
        definition = fx.job(name=JOB_NAME)
        raw = json.dumps(definition, separators=(',', ':'))
        created = fx.cli('create', '--data', raw, '--json')
        if mode == 'previous':
            prior_rejection(created, fx, definition)
        else:
            assert created.returncode == 0, created.stderr.replace(fx.token, '[fixture bearer]')
            job = json.loads(created.stdout)
            assert job['runner_type'] == 'llm' and job['runner_config'] == definition['runner_config']
            assert not fx.requests, 'job creation performed inference without a trigger'
            run = fx.trigger(JOB_NAME)
            run_id = run['id']
            assert run['job_id'] == job['id'] and run['trigger'] == 'manual'
            try:
                try:
                    fx.wait_held()
                except AssertionError:
                    fx.assert_clean()
                    raise AssertionError(('provider did not receive verified read', fx.run_get(run_id)))
                active = fx.cli_json('active', '--json')
                assert any(row['run_id'] == run_id and row['status'] == 'running' for row in active), active
                # Go exposes the upstream ID in progress; the current build uses an ordinal
                # instead, while its provider-facing pair must still match READ_ID.
                event_call_id = READ_ID if mode == 'go' else 'call-1'
                progress(wait_events(fx, run_id, 'tool_end'), run_id, event_call_id)
            finally:
                fx.release()
            final = fx.wait(run_id)
            assert final['status'] == 'succeeded' and final['response'] == fx.read_answer, final
            usage(final)
            events = wait_events(fx, run_id, 'succeeded')
            progress(events, run_id, event_call_id)
            terminal, = [e for e in events if e['event_type'] in ('succeeded', 'failed', 'cancelled', 'timed_out')]
            assert terminal['event_type'] == 'succeeded' and terminal['run_id'] == run_id
            usage(terminal['data'])
            assert len(fx.requests) == 2, 'expected exactly two provider requests'
    if mode == 'previous':
        print('OK previous: same named LLM definition rejected as unsupported (HTTP 400, no job, run, or inference)')
    else:
        print(f'OK {mode}: installed marker and withheld workspace read verified; '
              'active run and tool events visible before final response (2 provider requests)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('binary must be an absolute path to an existing executable')
    drive(args.binary.resolve(), args.mode)
