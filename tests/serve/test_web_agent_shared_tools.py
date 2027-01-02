#!/usr/bin/env python3
"""Web agent turns run full core tools via the shared engine with browser approvals and denial safety."""

import json
from pathlib import Path
import secrets
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, SYSTEM, receipt, tool_call, tool_names
from test_web_agent_controls import events, finish, json_request, start, text_of, until_prompt


def check(binary):
    created_name = 'created-' + secrets.token_hex(4) + '.txt'
    denied_write_name = 'denied-write-' + secrets.token_hex(4) + '.txt'
    shell_marker_name = 'shell-ran-' + secrets.token_hex(4) + '.txt'
    denied_shell_name = 'shell-denied-' + secrets.token_hex(4) + '.txt'
    initial_text = 'alpha-' + secrets.token_hex(6)
    edited_text = 'beta-' + secrets.token_hex(6)
    shell_token = 'ok-' + secrets.token_hex(6)

    calls_spec = [
        ('c_write_deny', 'write_file', {'path': denied_write_name, 'content': 'must-not-write\n'}),
        ('c_write_ok', 'write_file', {'path': created_name, 'content': initial_text + '\n'}),
        ('c_edit_deny', 'edit_file', {'path': created_name, 'old_text': initial_text, 'new_text': 'must-not-edit'}),
        ('c_edit_ok', 'edit_file', {'path': created_name, 'old_text': initial_text, 'new_text': edited_text}),
        ('c_shell_deny', 'shell', {'command': f'echo bad > {denied_shell_name}'}),
        ('c_shell_ok', 'shell', {'command': f'echo {shell_token} > {shell_marker_name} && cat {created_name}'}),
    ]

    def peer(body, index):
        assert tool_names(body) == {'read_file', 'write_file', 'edit_file', 'glob', 'grep', 'shell'}, tool_names(body)
        messages = body['messages']
        assert SYSTEM in messages[0]['content']
        if index < len(calls_spec):
            if index > 0:
                prev_id, prev_name, prev_args = calls_spec[index - 1]
                out = receipt(messages, prev_id, prev_name, prev_args)
                if 'deny' in prev_id:
                    assert 'denied' in out.lower(), (prev_id, out)
                else:
                    assert 'denied' not in out.lower(), (prev_id, out)
            return tool_call(*calls_spec[index])
        assert index == len(calls_spec), index
        shell_out = receipt(messages, *calls_spec[-1])
        assert edited_text in shell_out and 'exit_code: 0' in shell_out, shell_out
        return f'Completed edit and shell: {edited_text} / {shell_token}.'

    enabled = ('read_file', 'write_file', 'edit_file', 'glob', 'grep', 'shell')
    with Fixture(peer, enabled=enabled) as fx:
        # Increase agent max_turns to cover 6 tool rounds + final answer.
        manifest = (fx.bundle / 'agent.yaml').read_text(encoding='utf-8').replace('max_turns: 4', 'max_turns: 10')
        (fx.bundle / 'agent.yaml').write_text(manifest, encoding='utf-8')
        with fx.serve(binary) as server:
            with start(server, 'Run write, edit, and shell with approvals.', agent=fx.agent, token=fx.token) as (_, response):
                stream = events(response)
                sid = response.headers['X-Session-ID']
                rid = response.headers['X-Response-ID']
                auth = dict(sid=sid, token=fx.token)
                route = f'/v1/sessions/{sid}/approval'

                for call_id, name, args in calls_spec:
                    prompt = until_prompt(stream)
                    choices = {item['choice']: item['index'] for item in prompt['options']}
                    assert set(choices) == {'once', 'deny'}, prompt
                    if name in ('write_file', 'edit_file'):
                        assert prompt['is_write'] is True and prompt.get('is_shell') is False, prompt
                        assert args['path'] in prompt['path'], prompt
                    elif name == 'shell':
                        assert prompt.get('is_shell') is True and prompt['is_write'] is False, prompt
                        assert prompt['path'] == args['command'], prompt
                        assert prompt.get('work_dir') == str(fx.workspace), prompt

                    # Verify effect has not happened before decision.
                    if call_id == 'c_write_ok':
                        assert not (fx.workspace / created_name).exists()
                    elif call_id == 'c_edit_ok':
                        assert (fx.workspace / created_name).read_text(encoding='utf-8') == initial_text + '\n'
                    elif call_id == 'c_shell_ok':
                        assert not (fx.workspace / shell_marker_name).exists()

                    choice_key = 'deny' if 'deny' in call_id else 'once'
                    res = json_request(server, 'POST', route, payload={
                        'approval_id': prompt['approval_id'],
                        'response_id': rid,
                        'choice': choices[choice_key],
                        'resume_auto': False,
                    }, **auth)
                    assert res['status'] == 'ok', res
                    assert res['outcome'] == ('denied' if choice_key == 'deny' else 'accepted'), res

                done = finish(stream, 'response.completed')
                assert text_of(done) == f'Completed edit and shell: {edited_text} / {shell_token}.'

            # Verify denied actions never happened and approved actions did.
            assert not (fx.workspace / denied_write_name).exists(), 'denied write_file created file'
            assert not (fx.workspace / denied_shell_name).exists(), 'denied shell created marker'
            assert (fx.workspace / created_name).read_text(encoding='utf-8') == edited_text + '\n'
            assert (fx.workspace / shell_marker_name).read_text(encoding='utf-8').strip() == shell_token

            # Verify transcript preserves all tool calls and error flags across incremental rows (matching Go).
            selected = json_request(
                server, 'GET',
                f'/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1&selected_session={sid}',
                token=fx.token,
            )
            messages = selected['selected_transcript']['bodies']['messages']
            calls = [
                p for m in messages if m['role'] == 'assistant'
                for p in m['parts'] if p['type'] in ('tool_call', 'tool_activity')
            ]
            assert [(a['tool_call_id'], a['tool_name'], 'error' if (a.get('tool_error') or a.get('tool_status') == 'error') else 'done') for a in calls] == [
                ('c_write_deny', 'write_file', 'error'),
                ('c_write_ok', 'write_file', 'done'),
                ('c_edit_deny', 'edit_file', 'error'),
                ('c_edit_ok', 'edit_file', 'done'),
                ('c_shell_deny', 'shell', 'error'),
                ('c_shell_ok', 'shell', 'done'),
            ], calls
        fx.assert_clean()


if __name__ == '__main__':
    check(Path(sys.argv[1]))
    print('OK: web agent shared engine runs write_file, edit_file, shell with browser approvals and denial safety')
