#!/usr/bin/env python3
"""Native named job refusal controls and an explicitly scoped real read."""

import json
from pathlib import Path
import secrets
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import (READ_ID, READ_PROMPT, SYSTEM, last_user, receipt,
                         text_content, tool_call, tool_names)
from named_agent_job_fixture import Fixture, READ_ARGS


class Controls(Fixture):
    ESCAPE_PROMPT = 'Read the fixture link.'
    WRITE_PROMPT = 'Return only the synthetic unadvertised write call.'
    escape = ('b7a-refused-read', 'read_file', {'path': 'outside-link.txt'})
    write = ('b7a-refused-write', 'write_file', {'path': 'must-not-exist.txt', 'content': 'synthetic'})
    read = (READ_ID, 'read_file', READ_ARGS)

    def reply(self, body, index):
        messages = body['messages']
        wire = json.dumps(messages)
        assert tool_names(body) == {'read_file'}, 'named job advertised non-read tools'
        prompt = last_user(body).strip()
        assert any(m.get('role') == 'system' and SYSTEM in text_content(m) for m in messages), (
            'named job lost its installed profile instructions')
        assert self.outside_value not in wire, 'outside workspace bytes reached the peer'
        if index <= 2:
            assert prompt == (self.ESCAPE_PROMPT, self.WRITE_PROMPT, READ_PROMPT)[index]
            assert not any(m['role'] == 'tool' for m in messages), 'denied operation was replayed'
            assert self.read_value not in wire, 'workspace evidence leaked before the read'
            return tool_call(*(self.escape, self.write, self.read)[index])
        assert index == 3 and prompt == READ_PROMPT, 'unexpected provider call or fallback'
        result = receipt(messages, *self.read)
        assert self.read_value in result, 'paired read lacked withheld workspace evidence'
        # Compute the answer from the observed tool result, not from fixture data.
        evidence, = [word for word in result.split() if word.startswith('observation-')]
        assert evidence == self.read_value
        return f'Observed repository value: {evidence}.'


def static_rejection(fx, payload, diagnostic):
    result = fx.cli('create', '--data', json.dumps(payload))
    assert result.returncode != 0, ('invalid definition accepted', payload['name'])
    error = result.stderr.casefold()
    assert '400' in error and diagnostic in error, (payload['name'], error)
    assert fx.token not in result.stderr and not result.stdout.strip()
    assert not fx.requests, 'invalid definition dispatched to the provider'


def policy_rejection(fx, payload):
    # Profile and model policy are intentionally checked at execution. A
    # reusable job must not silently pick a default when current policy denies it.
    created = fx.create(payload)
    queued = fx.trigger(payload['name'])
    run = fx.wait(queued['id'])
    assert run['job_id'] == created['id'] and run['status'] == 'failed', (payload['name'], run)
    assert run.get('exit_code') == 68 and run.get('error'), (payload['name'], run)
    assert not run.get('response'), (payload['name'], run)
    assert fx.token not in json.dumps(run)
    types = [event['event_type'] for event in fx.run_events(queued['id'])]
    assert types[-1] == 'failed' and not {'tool_start', 'tool_end'} & set(types), types
    assert not fx.requests, 'denied profile or model dispatched to the provider'


def check(binary):
    with Controls(binary) as fx:
        outside = fx.root / 'outside.txt'
        fx.outside_value = 'outside-' + secrets.token_hex(16)
        outside.write_text(fx.outside_value + '\n', encoding='utf-8')
        link = fx.workspace / fx.escape[-1]['path']
        link.symlink_to(outside)
        original_paths = sorted(p.relative_to(fx.workspace) for p in fx.workspace.rglob('*'))

        with watch_effect(fx.read_path, opens=True) as read_effects, \
                watch_effect(outside, opens=True) as outside_effects:
            # Omission is not consent, even with an installed read-capable profile.
            for missing in ('tools', 'read_dir'):
                payload = fx.job('no-consent-' + missing)
                del payload['runner_config'][missing]
                static_rejection(fx, payload, missing)
            static_rejection(fx, fx.job('broad-tool', runner_config={'tools': 'all'}), 'read_file')
            static_rejection(fx, fx.job('outside-permission', runner_config={
                'read_dir': [str(fx.root)]}), 'read_dir')
            static_rejection(fx, fx.job('unsupported-notify', runner_config={
                'notify_when_done': True}), 'unsupported')
            static_rejection(fx, fx.job('unsupported-session', runner_config={
                'persist_session': True}), 'persist_session')

            policy_rejection(fx, fx.job('absent-profile', runner_config={
                'agent_name': 'missing-' + secrets.token_hex(8)}))
            policy_rejection(fx, fx.job('restricted-model', runner_config={
                'model': 'model-not-on-provider-allowlist'}))

            manifest = fx.bundle / 'agent.yaml'
            installed = manifest.read_text(encoding='utf-8')
            for name, field in (('profile-omits-workspace', 'workspace:'),
                                ('profile-omits-tool-consent', 'tools:')):
                lines = installed.splitlines(keepends=True)
                changed = ''.join(line for line in lines if not line.startswith(field))
                assert changed != installed, ('fixture lacked explicit manifest field', field)
                manifest.write_text(changed, encoding='utf-8')
                policy_rejection(fx, fx.job(name))
            manifest.write_text(installed, encoding='utf-8')

            # Update only the disposable Go config. Effective preferences must
            # win over both the installed profile and explicit job selection.
            baseline = fx.config.read_text(encoding='utf-8')
            fx.stop()
            fx.config.write_text(baseline + '\nagents:\n  preferences:\n'
                                 f'    {fx.agent}:\n      tools_disabled: [read_file]\n', encoding='utf-8')
            fx.start()
            policy_rejection(fx, fx.job('disabled-read-tool'))
            fx.stop()
            fx.config.write_text(baseline, encoding='utf-8')
            fx.start()
            assert not read_effects() and not outside_effects(), 'refused job touched evidence'

            valid = fx.create(fx.job('explicit-read-control'))
            # The same valid job cannot be dispatched without loopback bearer authorization.
            status, _ = fx.api('POST', f"/v2/jobs/{valid['id']}/trigger", auth=False)
            assert status == 401, status
            assert not fx.requests and not read_effects() and not outside_effects()

            # A model can emit calls not present in its tool schema. Both the
            # scoped symlink escape and the unadvertised write must fail closed,
            # with no tool follow-up or successful terminal response.
            for total, (name, prompt) in enumerate((('symlink-denial', fx.ESCAPE_PROMPT),
                                                     ('write-denial', fx.WRITE_PROMPT)), start=1):
                fx.create(fx.job(name, runner_config={'instructions': prompt}))
                denied = fx.wait(fx.trigger(name)['id'])
                assert denied['status'] == 'failed' and denied.get('exit_code') == 71, denied
                assert denied.get('error'), denied
                assert not denied.get('response') and len(fx.requests) == total, denied
                assert not read_effects() and not outside_effects(), 'denied call touched evidence'
                assert not (fx.workspace / fx.write[-1]['path']).exists(), 'unadvertised write executed'

            run = fx.wait(fx.trigger('explicit-read-control')['id'])
            assert run['job_id'] == valid['id'] and run['status'] == 'succeeded', run
            assert run['response'].strip() == fx.read_answer and not run.get('error'), run
            assert len(fx.requests) == 4, 'incorrect provider turn count'
            assert read_effects() == [0x20], 'expected one data open and no workspace write'
            assert not outside_effects(), 'read escaped the workspace or wrote outside it'

        assert link.is_symlink() and link.resolve() == outside
        assert sorted(p.relative_to(fx.workspace) for p in fx.workspace.rglob('*')) == original_paths
        assert outside.read_text(encoding='utf-8') == fx.outside_value + '\n'
        assert fx.read_path.read_text(encoding='utf-8') == fx.read_value + '\n'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: python3 -B tests/jobs/test_named_agent_controls.py /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('OK: named job policy, bearer and scoped-read controls')
